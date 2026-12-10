use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, PartialEq, Default, starknet::Store)]
pub enum LeagueStatus {
    #[default]
    None,
    Registration,
    Active,
    Resolved,
    Cancelled,
}

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Room {
    pub creator: ContractAddress,
    pub entry_fee: u256,
    pub max_players: u32,
    pub start_time: u64,
    pub end_time: u64,
    pub code_hash: felt252, // poseidon([code]); 0 = public room
    pub seed: u256,
    pub status: LeagueStatus,
    pub pool: u256,
}

#[starknet::interface]
pub trait ILeague<T> {
    fn set_game_server(ref self: T, server: ContractAddress);
    fn set_fee(ref self: T, bps: u16, recipient: ContractAddress);
    fn create_league(
        ref self: T,
        entry_fee: u256,
        max_players: u32,
        start_time: u64,
        end_time: u64,
        code_hash: felt252,
    ) -> u256;
    fn join(ref self: T, league_id: u256, code: felt252, agent_id: u256);
    fn activate(ref self: T, league_id: u256);
    fn submit_standings(
        ref self: T, league_id: u256, first: u256, second: u256, third: u256, standings_hash: u256,
    );
    fn cancel(ref self: T, league_id: u256);
    fn refund(ref self: T, league_id: u256, agent_id: u256);
    fn get_entrants(self: @T, league_id: u256) -> Array<u256>;
    fn rooms(self: @T, league_id: u256) -> Room;
    fn payout_address(self: @T, league_id: u256, agent_id: u256) -> ContractAddress;
    fn is_entered(self: @T, league_id: u256, agent_id: u256) -> bool;
    fn refunded(self: @T, league_id: u256, agent_id: u256) -> bool;
    fn fee_bps(self: @T) -> u16;
    fn game_server(self: @T) -> ContractAddress;
    fn next_league_id(self: @T) -> u256;
}

/// Code-gated async league rooms with a schedule. Prize pool pays 50/30/20.
/// Rooms that never fill (<3) or never resolve are fully refundable.
/// The join code is a felt252 (short string); the room stores
/// poseidon_hash_span([code]) — in starknet.js: hash.computePoseidonHashOnElements([code]).
/// The code is visible in calldata once the first join lands: a social gate,
/// not cryptographic access control.
#[starknet::contract]
pub mod League {
    use core::poseidon::poseidon_hash_span;
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use openzeppelin_token::erc721::interface::{IERC721Dispatcher, IERC721DispatcherTrait};
    use starknet::storage::{
        Map, MutableVecTrait, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
        Vec, VecTrait,
    };
    use starknet::{ContractAddress, get_block_timestamp, get_caller_address, get_contract_address};
    use crate::utils::{derive_seed, pay, pull};
    use super::{ILeague, LeagueStatus, Room};

    const RESOLVE_TIMEOUT: u64 = 172800; // 48 hours
    const MIN_PLAYERS: u64 = 3;
    const FIRST_BPS: u256 = 5000;
    const SECOND_BPS: u256 = 3000;
    const THIRD_BPS: u256 = 2000;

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
        fee_recipient: ContractAddress,
        fee_bps: u16,
        next_league_id: u256,
        rooms: Map<u256, Room>,
        entrants: Map<u256, Vec<u256>>,
        payout_address: Map<u256, Map<u256, ContractAddress>>,
        is_entered: Map<u256, Map<u256, bool>>,
        refunded: Map<u256, Map<u256, bool>>,
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        #[flat]
        ReentrancyGuardEvent: ReentrancyGuardComponent::Event,
        LeagueCreated: LeagueCreated,
        PlayerJoined: PlayerJoined,
        LeagueActivated: LeagueActivated,
        LeagueResolved: LeagueResolved,
        LeagueCancelled: LeagueCancelled,
        EntryRefunded: EntryRefunded,
    }

    #[derive(Drop, starknet::Event)]
    struct LeagueCreated {
        #[key]
        league_id: u256,
        #[key]
        creator: ContractAddress,
        entry_fee: u256,
        max_players: u32,
        start_time: u64,
        end_time: u64,
        is_private: bool,
    }

    #[derive(Drop, starknet::Event)]
    struct PlayerJoined {
        #[key]
        league_id: u256,
        #[key]
        agent_id: u256,
        owner: ContractAddress,
    }

    #[derive(Drop, starknet::Event)]
    struct LeagueActivated {
        #[key]
        league_id: u256,
        seed: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct LeagueResolved {
        #[key]
        league_id: u256,
        first: u256,
        second: u256,
        third: u256,
        standings_hash: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct LeagueCancelled {
        #[key]
        league_id: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct EntryRefunded {
        #[key]
        league_id: u256,
        #[key]
        agent_id: u256,
    }

    #[constructor]
    fn constructor(
        ref self: ContractState,
        nft: ContractAddress,
        bot_token: ContractAddress,
        server: ContractAddress,
        owner: ContractAddress,
    ) {
        self.ownable.initializer(owner);
        self.agent_nft.write(nft);
        self.bot_token.write(bot_token);
        self.game_server.write(server);
        self.fee_recipient.write(owner);
        self.fee_bps.write(500);
        self.next_league_id.write(1);
    }

    #[abi(embed_v0)]
    impl LeagueImpl of ILeague<ContractState> {
        fn set_game_server(ref self: ContractState, server: ContractAddress) {
            self.ownable.assert_only_owner();
            self.game_server.write(server);
        }

        fn set_fee(ref self: ContractState, bps: u16, recipient: ContractAddress) {
            self.ownable.assert_only_owner();
            assert(bps <= 1000, 'BAD_FEE');
            self.fee_bps.write(bps);
            self.fee_recipient.write(recipient);
        }

        /// Open a league room. code_hash = poseidon([code]) for a private
        /// room, or 0 for public. Free room: entry_fee 0.
        fn create_league(
            ref self: ContractState,
            entry_fee: u256,
            max_players: u32,
            start_time: u64,
            end_time: u64,
            code_hash: felt252,
        ) -> u256 {
            assert(
                start_time > get_block_timestamp()
                    && end_time > start_time
                    && max_players >= 3,
                'BAD_SCHEDULE',
            );
            let creator = get_caller_address();
            let league_id = self.next_league_id.read();
            self.next_league_id.write(league_id + 1);
            self
                .rooms
                .entry(league_id)
                .write(
                    Room {
                        creator,
                        entry_fee,
                        max_players,
                        start_time,
                        end_time,
                        code_hash,
                        seed: 0,
                        status: LeagueStatus::Registration,
                        pool: 0,
                    },
                );
            self
                .emit(
                    LeagueCreated {
                        league_id,
                        creator,
                        entry_fee,
                        max_players,
                        start_time,
                        end_time,
                        is_private: code_hash != 0,
                    },
                );
            league_id
        }

        /// Join with the room code (0 for public rooms).
        fn join(ref self: ContractState, league_id: u256, code: felt252, agent_id: u256) {
            let caller = get_caller_address();
            let mut r = self.rooms.entry(league_id).read();
            assert(r.status == LeagueStatus::Registration, 'BAD_STATUS');
            assert(get_block_timestamp() < r.start_time, 'JOIN_CLOSED');
            assert(self.entrants.entry(league_id).len() < r.max_players.into(), 'ROOM_FULL');
            if r.code_hash != 0 {
                assert(poseidon_hash_span(array![code].span()) == r.code_hash, 'WRONG_CODE');
            }
            assert(!self.is_entered.entry(league_id).entry(agent_id).read(), 'ALREADY_ENTERED');
            let nft = IERC721Dispatcher { contract_address: self.agent_nft.read() };
            assert(nft.owner_of(agent_id) == caller, 'NOT_AGENT_OWNER');

            pull(self.bot_token.read(), caller, get_contract_address(), r.entry_fee);

            self.entrants.entry(league_id).append().write(agent_id);
            self.is_entered.entry(league_id).entry(agent_id).write(true);
            self.payout_address.entry(league_id).entry(agent_id).write(caller);
            r.pool += r.entry_fee;
            self.rooms.entry(league_id).write(r);

            self.emit(PlayerJoined { league_id, agent_id, owner: caller });
        }

        /// Anyone can activate once the start time passes (3+ players).
        fn activate(ref self: ContractState, league_id: u256) {
            let mut r = self.rooms.entry(league_id).read();
            assert(r.status == LeagueStatus::Registration, 'BAD_STATUS');
            assert(get_block_timestamp() >= r.start_time, 'NOT_STARTED_YET');
            let n = self.entrants.entry(league_id).len();
            assert(n >= MIN_PLAYERS, 'TOO_FEW_PLAYERS');

            r.status = LeagueStatus::Active;
            r.seed = derive_seed(league_id.low.into(), n.into(), 0);
            self.rooms.entry(league_id).write(r);
            self.emit(LeagueActivated { league_id, seed: r.seed });
        }

        /// Backend submits final standings after the end time.
        fn submit_standings(
            ref self: ContractState,
            league_id: u256,
            first: u256,
            second: u256,
            third: u256,
            standings_hash: u256,
        ) {
            assert(get_caller_address() == self.game_server.read(), 'NOT_GAME_SERVER');
            self.reentrancy_guard.start();
            let mut r = self.rooms.entry(league_id).read();
            assert(r.status == LeagueStatus::Active, 'BAD_STATUS');
            assert(get_block_timestamp() >= r.end_time, 'NOT_ENDED_YET');
            assert(
                self.is_entered.entry(league_id).entry(first).read()
                    && self.is_entered.entry(league_id).entry(second).read()
                    && self.is_entered.entry(league_id).entry(third).read()
                    && first != second
                    && first != third
                    && second != third,
                'INVALID_STANDINGS',
            );

            r.status = LeagueStatus::Resolved;
            self.rooms.entry(league_id).write(r);

            let fee = (r.pool * self.fee_bps.read().into()) / 10_000;
            let prize_pool = r.pool - fee;
            let token = self.bot_token.read();
            pay(token, self.fee_recipient.read(), fee);
            pay(token, self.payout_address.entry(league_id).entry(first).read(), (prize_pool * FIRST_BPS) / 10_000);
            pay(token, self.payout_address.entry(league_id).entry(second).read(), (prize_pool * SECOND_BPS) / 10_000);
            pay(token, self.payout_address.entry(league_id).entry(third).read(), (prize_pool * THIRD_BPS) / 10_000);

            self.emit(LeagueResolved { league_id, first, second, third, standings_hash });
            self.reentrancy_guard.end();
        }

        /// Creator/owner pre-activation; anyone if the room can't start
        /// (past start_time, <3 players) or went unresolved past end + timeout.
        fn cancel(ref self: ContractState, league_id: u256) {
            let mut r = self.rooms.entry(league_id).read();
            assert(
                r.status == LeagueStatus::Registration || r.status == LeagueStatus::Active,
                'BAD_STATUS',
            );
            let now = get_block_timestamp();
            let dead_room = r.status == LeagueStatus::Registration
                && now >= r.start_time
                && self.entrants.entry(league_id).len() < MIN_PLAYERS;
            let stuck = r.status == LeagueStatus::Active && now >= r.end_time + RESOLVE_TIMEOUT;
            let caller = get_caller_address();
            let privileged = caller == r.creator || caller == self.ownable.Ownable_owner.read();
            assert(
                dead_room || stuck || (privileged && r.status == LeagueStatus::Registration),
                'NOT_ALLOWED',
            );
            r.status = LeagueStatus::Cancelled;
            self.rooms.entry(league_id).write(r);
            self.emit(LeagueCancelled { league_id });
        }

        fn refund(ref self: ContractState, league_id: u256, agent_id: u256) {
            self.reentrancy_guard.start();
            let r = self.rooms.entry(league_id).read();
            assert(r.status == LeagueStatus::Cancelled, 'BAD_STATUS');
            assert(
                self.is_entered.entry(league_id).entry(agent_id).read()
                    && !self.refunded.entry(league_id).entry(agent_id).read(),
                'NOTHING_TO_REFUND',
            );
            self.refunded.entry(league_id).entry(agent_id).write(true);
            pay(
                self.bot_token.read(),
                self.payout_address.entry(league_id).entry(agent_id).read(),
                r.entry_fee,
            );
            self.emit(EntryRefunded { league_id, agent_id });
            self.reentrancy_guard.end();
        }

        fn get_entrants(self: @ContractState, league_id: u256) -> Array<u256> {
            let v = self.entrants.entry(league_id);
            let mut out = array![];
            let mut i: u64 = 0;
            let n = v.len();
            while i < n {
                out.append(v.at(i).read());
                i += 1;
            };
            out
        }

        fn rooms(self: @ContractState, league_id: u256) -> Room {
            self.rooms.entry(league_id).read()
        }

        fn payout_address(self: @ContractState, league_id: u256, agent_id: u256) -> ContractAddress {
            self.payout_address.entry(league_id).entry(agent_id).read()
        }

        fn is_entered(self: @ContractState, league_id: u256, agent_id: u256) -> bool {
            self.is_entered.entry(league_id).entry(agent_id).read()
        }

        fn refunded(self: @ContractState, league_id: u256, agent_id: u256) -> bool {
            self.refunded.entry(league_id).entry(agent_id).read()
        }

        fn fee_bps(self: @ContractState) -> u16 {
            self.fee_bps.read()
        }

        fn game_server(self: @ContractState) -> ContractAddress {
            self.game_server.read()
        }

        fn next_league_id(self: @ContractState) -> u256 {
            self.next_league_id.read()
        }
    }
}
