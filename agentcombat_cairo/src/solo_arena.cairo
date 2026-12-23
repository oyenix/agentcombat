use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, PartialEq, Default, starknet::Store)]
pub enum SoloStatus {
    #[default]
    None,
    Pending,
    Resolved,
    Reclaimed,
}

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Game {
    pub player: ContractAddress,
    pub agent_id: u256,
    pub bot_id: u256, // reference only, never validated
    pub stake: u256,
    pub created_at: u64,
    pub status: SoloStatus,
    pub player_won: bool,
    pub moves_hash: u256,
}

#[starknet::interface]
pub trait ISoloArena<T> {
    fn play(ref self: T, agent_id: u256, bot_id: u256, stake: u256) -> u256;
    fn reclaim(ref self: T, game_id: u256);
    fn submit_result(ref self: T, game_id: u256, player_won: bool, moves_hash: u256);
    fn set_game_server(ref self: T, game_server: ContractAddress);
    fn fund_house(ref self: T, amount: u256);
    fn withdraw_house(ref self: T, amount: u256);
    fn max_stake(self: @T) -> u256;
    fn get_game(self: @T, game_id: u256) -> Game;
    fn reserved(self: @T) -> u256;
    fn game_server(self: @T) -> ContractAddress;
    fn next_game_id(self: @T) -> u256;
}

/// SoloArena — stake escrow for live Agent Combat fights (Starknet port).
/// A win pays 1.8x from stake + house bankroll; a loss keeps the stake in the
/// house; if the server never resolves the player can reclaim after 1 hour.
/// Every accepted stake reserves its potential payout so the house can't take
/// bets it can't pay and the owner can't withdraw funds backing pending games.
/// Stake is STRK (ERC20): the player must approve this contract first.
#[starknet::contract]
pub mod SoloArena {
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use openzeppelin_token::erc20::interface::{IERC20Dispatcher, IERC20DispatcherTrait};
    use openzeppelin_token::erc721::interface::{IERC721Dispatcher, IERC721DispatcherTrait};
    use starknet::storage::{
        Map, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
    };
    use starknet::{ContractAddress, get_block_timestamp, get_caller_address, get_contract_address};
    use crate::utils::{derive_seed, pay, pull};
    use super::{Game, ISoloArena, SoloStatus};

    const PAYOUT_NUM: u256 = 18; // win pays 1.8x the stake
    const PAYOUT_DEN: u256 = 10;
    const RECLAIM_AFTER: u64 = 3600;

    component!(path: OwnableComponent, storage: ownable, event: OwnableEvent);
    component!(
        path: ReentrancyGuardComponent, storage: reentrancy_guard, event: ReentrancyGuardEvent,
    );

    #[abi(embed_v0)]
    impl OwnableMixinImpl = OwnableComponent::OwnableMixinImpl<ContractState>;
    impl OwnableInternalImpl = OwnableComponent::InternalImpl<ContractState>;
    impl ReentrancyInternalImpl = ReentrancyGuardComponent::InternalImpl<ContractState>;

    #[storage]
    struct Storage {
        #[substorage(v0)]
        ownable: OwnableComponent::Storage,
        #[substorage(v0)]
        reentrancy_guard: ReentrancyGuardComponent::Storage,
        agent_nft: ContractAddress,
        bot_token: ContractAddress,
        game_server: ContractAddress,
        next_game_id: u256,
        games: Map<u256, Game>,
        /// Total potential payouts of all pending games.
        reserved: u256,
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        #[flat]
        ReentrancyGuardEvent: ReentrancyGuardComponent::Event,
        SoloPlayed: SoloPlayed,
        SoloResolved: SoloResolved,
        SoloReclaimed: SoloReclaimed,
        GameServerChanged: GameServerChanged,
        HouseFunded: HouseFunded,
        HouseWithdrawn: HouseWithdrawn,
    }

    #[derive(Drop, starknet::Event)]
    struct SoloPlayed {
        #[key]
        game_id: u256,
        #[key]
        agent_id: u256,
        #[key]
        bot_id: u256,
        player: ContractAddress,
        stake: u256,
        seed: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct SoloResolved {
        #[key]
        game_id: u256,
        player_won: bool,
        payout: u256,
        moves_hash: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct SoloReclaimed {
        #[key]
        game_id: u256,
        #[key]
        player: ContractAddress,
        stake: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct GameServerChanged {
        #[key]
        game_server: ContractAddress,
    }

    #[derive(Drop, starknet::Event)]
    struct HouseFunded {
        #[key]
        from: ContractAddress,
        amount: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct HouseWithdrawn {
        #[key]
        to: ContractAddress,
        amount: u256,
    }

    #[constructor]
    fn constructor(
        ref self: ContractState,
        agent_nft: ContractAddress,
        bot_token: ContractAddress,
        game_server: ContractAddress,
        owner: ContractAddress,
    ) {
        self.ownable.initializer(owner);
        self.agent_nft.write(agent_nft);
        self.bot_token.write(bot_token);
        self.game_server.write(game_server);
        self.next_game_id.write(1);
        self.emit(GameServerChanged { game_server });
    }

    /// Reserved amount for a stake: the stake itself + the house's 0.8x.
    fn reserve_for(stake: u256) -> u256 {
        stake + (stake * (PAYOUT_NUM - PAYOUT_DEN)) / PAYOUT_DEN
    }

    #[generate_trait]
    impl InternalImpl of InternalTrait {
        fn balance(self: @ContractState) -> u256 {
            IERC20Dispatcher { contract_address: self.bot_token.read() }
                .balance_of(get_contract_address())
        }
    }

    #[abi(embed_v0)]
    impl SoloArenaImpl of ISoloArena<ContractState> {
        /// Stake `stake` STRK on your next live fight. agent_id must be yours.
        /// bot_id is a reference the backend echoes back; never validated.
        fn play(ref self: ContractState, agent_id: u256, bot_id: u256, stake: u256) -> u256 {
            let caller = get_caller_address();
            let nft = IERC721Dispatcher { contract_address: self.agent_nft.read() };
            assert(nft.owner_of(agent_id) == caller, 'NOT_AGENT_OWNER');
            assert(stake != 0, 'ZERO_STAKE');

            // House must cover the win payout beyond the stake: extra = 0.8x.
            let extra_needed = (stake * (PAYOUT_NUM - PAYOUT_DEN)) / PAYOUT_DEN;
            let free_before = self.balance() - self.reserved.read();
            assert(extra_needed <= free_before, 'STAKE_TOO_LARGE');

            pull(self.bot_token.read(), caller, get_contract_address(), stake);

            let game_id = self.next_game_id.read();
            self.next_game_id.write(game_id + 1);
            self
                .games
                .entry(game_id)
                .write(
                    Game {
                        player: caller,
                        agent_id,
                        bot_id,
                        stake,
                        created_at: get_block_timestamp(),
                        status: SoloStatus::Pending,
                        player_won: false,
                        moves_hash: 0,
                    },
                );
            self.reserved.write(self.reserved.read() + stake + extra_needed);

            let seed = derive_seed(caller.into(), game_id.low.into(), 0);
            self.emit(SoloPlayed { game_id, agent_id, bot_id, player: caller, stake, seed });
            game_id
        }

        /// Refund path if the game server never resolves the fight.
        fn reclaim(ref self: ContractState, game_id: u256) {
            self.reentrancy_guard.start();
            let caller = get_caller_address();
            let mut g = self.games.entry(game_id).read();
            assert(g.status == SoloStatus::Pending, 'GAME_NOT_PENDING');
            assert(g.player == caller, 'NOT_YOUR_GAME');
            assert(
                get_block_timestamp() >= g.created_at + RECLAIM_AFTER, 'TOO_EARLY_TO_RECLAIM',
            );

            g.status = SoloStatus::Reclaimed;
            self.games.entry(game_id).write(g);
            self.reserved.write(self.reserved.read() - reserve_for(g.stake));

            pay(self.bot_token.read(), caller, g.stake);
            self.emit(SoloReclaimed { game_id, player: caller, stake: g.stake });
            self.reentrancy_guard.end();
        }

        /// Called by the backend with the LIVE fight's outcome.
        fn submit_result(ref self: ContractState, game_id: u256, player_won: bool, moves_hash: u256) {
            assert(get_caller_address() == self.game_server.read(), 'NOT_GAME_SERVER');
            self.reentrancy_guard.start();
            let mut g = self.games.entry(game_id).read();
            assert(g.status == SoloStatus::Pending, 'GAME_NOT_PENDING');

            g.status = SoloStatus::Resolved;
            g.player_won = player_won;
            g.moves_hash = moves_hash;
            self.games.entry(game_id).write(g);
            self.reserved.write(self.reserved.read() - reserve_for(g.stake));

            let mut payout: u256 = 0;
            if player_won {
                payout = (g.stake * PAYOUT_NUM) / PAYOUT_DEN;
                pay(self.bot_token.read(), g.player, payout);
            }
            self.emit(SoloResolved { game_id, player_won, payout, moves_hash });
            self.reentrancy_guard.end();
        }

        // ------------------------------------------------------------ admin
        fn set_game_server(ref self: ContractState, game_server: ContractAddress) {
            self.ownable.assert_only_owner();
            self.game_server.write(game_server);
            self.emit(GameServerChanged { game_server });
        }

        /// Add STRK to the house bankroll (needs prior approve).
        /// Plain STRK transfers to this contract also count toward the bankroll.
        fn fund_house(ref self: ContractState, amount: u256) {
            let caller = get_caller_address();
            pull(self.bot_token.read(), caller, get_contract_address(), amount);
            self.emit(HouseFunded { from: caller, amount });
        }

        /// Withdraw profits — only funds not backing pending games.
        fn withdraw_house(ref self: ContractState, amount: u256) {
            self.ownable.assert_only_owner();
            self.reentrancy_guard.start();
            assert(amount <= self.balance() - self.reserved.read(), 'INSUFFICIENT_FREE_BALANCE');
            let owner = self.ownable.Ownable_owner.read();
            pay(self.bot_token.read(), owner, amount);
            self.emit(HouseWithdrawn { to: owner, amount });
            self.reentrancy_guard.end();
        }

        // ------------------------------------------------------------ views
        fn max_stake(self: @ContractState) -> u256 {
            let free = self.balance() - self.reserved.read();
            (free * PAYOUT_DEN) / (PAYOUT_NUM - PAYOUT_DEN)
        }

        fn get_game(self: @ContractState, game_id: u256) -> Game {
            self.games.entry(game_id).read()
        }

        fn reserved(self: @ContractState) -> u256 {
            self.reserved.read()
        }

        fn game_server(self: @ContractState) -> ContractAddress {
            self.game_server.read()
        }

        fn next_game_id(self: @ContractState) -> u256 {
            self.next_game_id.read()
        }
    }
}
