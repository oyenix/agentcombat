use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, PartialEq, Default, starknet::Store)]
pub enum BattleStatus {
    #[default]
    None,
    Open, // challenge posted, waiting for accept
    Pending, // accepted, waiting for verified result
    Resolved,
    Cancelled,
}

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Battle {
    pub agent_a: u256,
    pub agent_b: u256,
    pub player_a: ContractAddress,
    pub player_b: ContractAddress,
    pub stake: u256, // per side, in STRK base units (0 = friendly)
    pub seed: u256,
    pub created_at: u64, // set at accept (Pending) for timeout math
    pub status: BattleStatus,
    pub winner_agent: u256,
}

#[starknet::interface]
pub trait IBattleArena<T> {
    fn set_game_server(ref self: T, new_server: ContractAddress);
    fn set_fee(ref self: T, new_fee_bps: u16, new_recipient: ContractAddress);
    fn set_quick_match(ref self: T, agent_id: u256, enabled: bool);
    fn challenge(ref self: T, my_agent: u256, target_agent: u256, stake: u256) -> u256;
    fn accept(ref self: T, battle_id: u256);
    fn cancel_challenge(ref self: T, battle_id: u256);
    fn quick_match(ref self: T, my_agent: u256, target_agent: u256) -> u256;
    fn submit_result(ref self: T, battle_id: u256, winner_agent: u256, moves_hash: u256);
    fn cancel_stale_battle(ref self: T, battle_id: u256);
    fn get_battle(self: @T, battle_id: u256) -> Battle;
    fn active_battle_of(self: @T, agent_id: u256) -> u256;
    fn quick_match_enabled(self: @T, agent_id: u256) -> bool;
    fn game_server(self: @T) -> ContractAddress;
    fn fee_bps(self: @T) -> u16;
    fn next_battle_id(self: @T) -> u256;
}

/// BattleArena v2 — consent, wagers, and verified results (Starknet port).
/// Stakes are STRK (ERC20): challenger/acceptor must approve this contract.
#[starknet::contract]
pub mod BattleArena {
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use openzeppelin_token::erc721::interface::{IERC721Dispatcher, IERC721DispatcherTrait};
    use starknet::storage::{
        Map, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
    };
    use starknet::{ContractAddress, get_block_timestamp, get_caller_address, get_contract_address};
    use crate::utils::{
        IBattleRecorderDispatcher, IBattleRecorderDispatcherTrait, derive_seed, pay, pull,
    };
    use super::{Battle, BattleStatus, IBattleArena};

    const RESULT_TIMEOUT: u64 = 3600; // 1 hour
    const ACCEPT_TIMEOUT: u64 = 86400; // 24 hours
    const WIN_XP: u64 = 100;
    const LOSS_XP: u64 = 25;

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
        next_battle_id: u256,
        battles: Map<u256, Battle>,
        active_battle_of: Map<u256, u256>,
        quick_match_enabled: Map<u256, bool>,
        opened_at: Map<u256, u64>,
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        #[flat]
        ReentrancyGuardEvent: ReentrancyGuardComponent::Event,
        ChallengeCreated: ChallengeCreated,
        ChallengeAccepted: ChallengeAccepted,
        QuickMatchStarted: QuickMatchStarted,
        BattleResolved: BattleResolved,
        BattleCancelled: BattleCancelled,
        QuickMatchSet: QuickMatchSet,
        GameServerUpdated: GameServerUpdated,
        FeeUpdated: FeeUpdated,
    }

    #[derive(Drop, starknet::Event)]
    struct ChallengeCreated {
        #[key]
        battle_id: u256,
        #[key]
        agent_a: u256,
        #[key]
        agent_b: u256,
        player_a: ContractAddress,
        player_b: ContractAddress,
        stake: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct ChallengeAccepted {
        #[key]
        battle_id: u256,
        seed: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct QuickMatchStarted {
        #[key]
        battle_id: u256,
        #[key]
        agent_a: u256,
        #[key]
        agent_b: u256,
        seed: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct BattleResolved {
        #[key]
        battle_id: u256,
        #[key]
        winner_agent: u256,
        moves_hash: u256,
        payout: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct BattleCancelled {
        #[key]
        battle_id: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct QuickMatchSet {
        #[key]
        agent_id: u256,
        enabled: bool,
    }

    #[derive(Drop, starknet::Event)]
    struct GameServerUpdated {
        #[key]
        new_server: ContractAddress,
    }

    #[derive(Drop, starknet::Event)]
    struct FeeUpdated {
        fee_bps: u16,
        fee_recipient: ContractAddress,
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
        self.fee_bps.write(250); // 2.5% of the pot
        self.next_battle_id.write(1);
    }

    #[generate_trait]
    impl InternalImpl of InternalTrait {
        fn nft(self: @ContractState) -> IERC721Dispatcher {
            IERC721Dispatcher { contract_address: self.agent_nft.read() }
        }
    }

    #[abi(embed_v0)]
    impl BattleArenaImpl of IBattleArena<ContractState> {
        // ------------------------------------------------------------ admin
        fn set_game_server(ref self: ContractState, new_server: ContractAddress) {
            self.ownable.assert_only_owner();
            self.game_server.write(new_server);
            self.emit(GameServerUpdated { new_server });
        }

        fn set_fee(ref self: ContractState, new_fee_bps: u16, new_recipient: ContractAddress) {
            self.ownable.assert_only_owner();
            assert(new_fee_bps <= 1000, 'FEE_TOO_HIGH'); // max 10%
            self.fee_bps.write(new_fee_bps);
            self.fee_recipient.write(new_recipient);
            self.emit(FeeUpdated { fee_bps: new_fee_bps, fee_recipient: new_recipient });
        }

        fn set_quick_match(ref self: ContractState, agent_id: u256, enabled: bool) {
            assert(self.nft().owner_of(agent_id) == get_caller_address(), 'NOT_AGENT_OWNER');
            self.quick_match_enabled.entry(agent_id).write(enabled);
            self.emit(QuickMatchSet { agent_id, enabled });
        }

        // -------------------------------------------------- challenge flow
        /// Post a challenge. `stake` STRK is pulled from you (0 = friendly).
        fn challenge(
            ref self: ContractState, my_agent: u256, target_agent: u256, stake: u256,
        ) -> u256 {
            let caller = get_caller_address();
            let nft = self.nft();
            assert(nft.owner_of(my_agent) == caller, 'NOT_AGENT_OWNER');
            assert(my_agent != target_agent, 'SELF_BATTLE');
            assert(self.active_battle_of.entry(my_agent).read() == 0, 'AGENT_BUSY');

            let target = nft.owner_of(target_agent);
            assert(target != caller, 'SELF_BATTLE');

            pull(self.bot_token.read(), caller, get_contract_address(), stake);

            let battle_id: u256 = self.next_battle_id.read();
            self.next_battle_id.write(battle_id + 1);
            self
                .battles
                .entry(battle_id)
                .write(
                    Battle {
                        agent_a: my_agent,
                        agent_b: target_agent,
                        player_a: caller,
                        player_b: target,
                        stake,
                        seed: 0,
                        created_at: 0,
                        status: BattleStatus::Open,
                        winner_agent: 0,
                    },
                );
            self.active_battle_of.entry(my_agent).write(battle_id);
            self.opened_at.entry(battle_id).write(get_block_timestamp());

            self
                .emit(
                    ChallengeCreated {
                        battle_id,
                        agent_a: my_agent,
                        agent_b: target_agent,
                        player_a: caller,
                        player_b: target,
                        stake,
                    },
                );
            battle_id
        }

        /// Accept a challenge against your agent, matching the stake.
        /// The seed is fixed HERE — after both sides committed.
        fn accept(ref self: ContractState, battle_id: u256) {
            let caller = get_caller_address();
            let mut b = self.battles.entry(battle_id).read();
            assert(b.status == BattleStatus::Open, 'BAD_BATTLE_STATUS');
            // Ownership may have changed since the challenge; re-check live.
            assert(self.nft().owner_of(b.agent_b) == caller, 'NOT_CHALLENGE_TARGET');
            assert(self.active_battle_of.entry(b.agent_b).read() == 0, 'AGENT_BUSY');

            pull(self.bot_token.read(), caller, get_contract_address(), b.stake);

            b.player_b = caller;
            b.status = BattleStatus::Pending;
            b.created_at = get_block_timestamp();
            b.seed = derive_seed(battle_id.low.into(), b.agent_a.low.into(), b.agent_b.low.into());
            self.battles.entry(battle_id).write(b);
            self.active_battle_of.entry(b.agent_b).write(battle_id);

            self.emit(ChallengeAccepted { battle_id, seed: b.seed });
        }

        /// Withdraw an unaccepted challenge (refunds stake). Anyone can sweep
        /// it after ACCEPT_TIMEOUT to free the challenger's agent.
        fn cancel_challenge(ref self: ContractState, battle_id: u256) {
            self.reentrancy_guard.start();
            let mut b = self.battles.entry(battle_id).read();
            assert(b.status == BattleStatus::Open, 'BAD_BATTLE_STATUS');
            let timed_out = get_block_timestamp() >= self.opened_at.entry(battle_id).read()
                + ACCEPT_TIMEOUT;
            assert(get_caller_address() == b.player_a || timed_out, 'TIMEOUT_NOT_REACHED');

            b.status = BattleStatus::Cancelled;
            self.battles.entry(battle_id).write(b);
            self.active_battle_of.entry(b.agent_a).write(0);
            pay(self.bot_token.read(), b.player_a, b.stake);
            self.emit(BattleCancelled { battle_id });
            self.reentrancy_guard.end();
        }

        // ------------------------------------------------------ quick match
        /// Instant zero-stake battle vs an opted-in agent.
        fn quick_match(ref self: ContractState, my_agent: u256, target_agent: u256) -> u256 {
            let caller = get_caller_address();
            let nft = self.nft();
            assert(nft.owner_of(my_agent) == caller, 'NOT_AGENT_OWNER');
            assert(my_agent != target_agent, 'SELF_BATTLE');
            assert(self.quick_match_enabled.entry(target_agent).read(), 'QUICKMATCH_NOT_ENABLED');
            assert(self.active_battle_of.entry(my_agent).read() == 0, 'AGENT_BUSY');
            assert(self.active_battle_of.entry(target_agent).read() == 0, 'AGENT_BUSY');

            let target = nft.owner_of(target_agent);
            assert(target != caller, 'SELF_BATTLE');

            let battle_id: u256 = self.next_battle_id.read();
            self.next_battle_id.write(battle_id + 1);
            let seed = derive_seed(battle_id.low.into(), my_agent.low.into(), target_agent.low.into());
            self
                .battles
                .entry(battle_id)
                .write(
                    Battle {
                        agent_a: my_agent,
                        agent_b: target_agent,
                        player_a: caller,
                        player_b: target,
                        stake: 0,
                        seed,
                        created_at: get_block_timestamp(),
                        status: BattleStatus::Pending,
                        winner_agent: 0,
                    },
                );
            self.active_battle_of.entry(my_agent).write(battle_id);
            self.active_battle_of.entry(target_agent).write(battle_id);

            self.emit(QuickMatchStarted { battle_id, agent_a: my_agent, agent_b: target_agent, seed });
            battle_id
        }

        // ---------------------------------------------------------- results
        /// Only the game server settles battles. moves_hash commits the full
        /// battle log for public replay audits.
        fn submit_result(ref self: ContractState, battle_id: u256, winner_agent: u256, moves_hash: u256) {
            assert(get_caller_address() == self.game_server.read(), 'NOT_GAME_SERVER');
            self.reentrancy_guard.start();
            let mut b = self.battles.entry(battle_id).read();
            assert(b.status == BattleStatus::Pending, 'BAD_BATTLE_STATUS');
            assert(winner_agent == b.agent_a || winner_agent == b.agent_b, 'INVALID_WINNER');

            b.status = BattleStatus::Resolved;
            b.winner_agent = winner_agent;
            self.battles.entry(battle_id).write(b);
            self.active_battle_of.entry(b.agent_a).write(0);
            self.active_battle_of.entry(b.agent_b).write(0);

            let loser_agent = if winner_agent == b.agent_a {
                b.agent_b
            } else {
                b.agent_a
            };
            let recorder = IBattleRecorderDispatcher { contract_address: self.agent_nft.read() };
            recorder.record_battle(winner_agent, true, WIN_XP);
            recorder.record_battle(loser_agent, false, LOSS_XP);

            // Payout: winner takes the pot minus protocol fee.
            let mut payout: u256 = 0;
            if b.stake > 0 {
                let pot = b.stake * 2;
                let fee = (pot * self.fee_bps.read().into()) / 10_000;
                payout = pot - fee;
                let winner_owner = if winner_agent == b.agent_a {
                    b.player_a
                } else {
                    b.player_b
                };
                let token = self.bot_token.read();
                pay(token, self.fee_recipient.read(), fee);
                pay(token, winner_owner, payout);
            }

            self.emit(BattleResolved { battle_id, winner_agent, moves_hash, payout });
            self.reentrancy_guard.end();
        }

        /// Refund both sides and free agents if the backend never resolves.
        fn cancel_stale_battle(ref self: ContractState, battle_id: u256) {
            self.reentrancy_guard.start();
            let mut b = self.battles.entry(battle_id).read();
            assert(b.status == BattleStatus::Pending, 'BAD_BATTLE_STATUS');
            assert(get_block_timestamp() >= b.created_at + RESULT_TIMEOUT, 'TIMEOUT_NOT_REACHED');

            b.status = BattleStatus::Cancelled;
            self.battles.entry(battle_id).write(b);
            self.active_battle_of.entry(b.agent_a).write(0);
            self.active_battle_of.entry(b.agent_b).write(0);

            if b.stake > 0 {
                let token = self.bot_token.read();
                pay(token, b.player_a, b.stake);
                pay(token, b.player_b, b.stake);
            }
            self.emit(BattleCancelled { battle_id });
            self.reentrancy_guard.end();
        }

        // ------------------------------------------------------------ views
        fn get_battle(self: @ContractState, battle_id: u256) -> Battle {
            self.battles.entry(battle_id).read()
        }

        fn active_battle_of(self: @ContractState, agent_id: u256) -> u256 {
            self.active_battle_of.entry(agent_id).read()
        }

        fn quick_match_enabled(self: @ContractState, agent_id: u256) -> bool {
            self.quick_match_enabled.entry(agent_id).read()
        }

        fn game_server(self: @ContractState) -> ContractAddress {
            self.game_server.read()
        }

        fn fee_bps(self: @ContractState) -> u16 {
            self.fee_bps.read()
        }

        fn next_battle_id(self: @ContractState) -> u256 {
            self.next_battle_id.read()
        }
    }
}
