use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, PartialEq, Default, starknet::Store)]
pub enum TournamentStatus {
    #[default]
    None,
    Registration,
    Started,
    Resolved,
    Cancelled,
}

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Info {
    pub entry_fee: u256,
    pub max_entrants: u32,
    pub registration_end: u64,
    pub started_at: u64,
    pub bracket_seed: u256,
    pub status: TournamentStatus,
    pub pool: u256,
}

#[starknet::interface]
pub trait ITournament<T> {
    fn set_game_server(ref self: T, server: ContractAddress);
    fn set_fee(ref self: T, bps: u16, recipient: ContractAddress);
    fn create_tournament(ref self: T, entry_fee: u256, max_entrants: u32, registration_end: u64) -> u256;
    fn enter(ref self: T, tid: u256, agent_id: u256);
    fn start(ref self: T, tid: u256);
    fn submit_podium(ref self: T, tid: u256, first: u256, second: u256, third: u256, bracket_hash: u256);
    fn cancel(ref self: T, tid: u256);
    fn refund(ref self: T, tid: u256, agent_id: u256);
    fn get_entrants(self: @T, tid: u256) -> Array<u256>;
    fn tournaments(self: @T, tid: u256) -> Info;
    fn payout_address(self: @T, tid: u256, agent_id: u256) -> ContractAddress;
    fn is_entered(self: @T, tid: u256, agent_id: u256) -> bool;
    fn refunded(self: @T, tid: u256, agent_id: u256) -> bool;
    fn fee_bps(self: @T) -> u16;
    fn game_server(self: @T) -> ContractAddress;
    fn next_tournament_id(self: @T) -> u256;
}

/// Bracket tournaments with an on-chain STRK prize pool. Prizes are 50/30/20 of
/// the post-fee pool. Entrants must approve this contract for the entry fee.
#[starknet::contract]
pub mod Tournament {
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use openzeppelin_token::erc721::interface::{IERC721Dispatcher, IERC721DispatcherTrait};
    use starknet::storage::{
        Map, MutableVecTrait, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
        Vec, VecTrait,
    };
    use starknet::{ContractAddress, get_block_timestamp, get_caller_address, get_contract_address};
    use crate::utils::{derive_seed, pay, pull};
    use super::{ITournament, Info, TournamentStatus};

    const RESOLVE_TIMEOUT: u64 = 172800; // 48 hours
    const MIN_ENTRANTS: u64 = 4;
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
        next_tournament_id: u256,
        tournaments: Map<u256, Info>,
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
        TournamentCreated: TournamentCreated,
        AgentEntered: AgentEntered,
        TournamentStarted: TournamentStarted,
        TournamentResolved: TournamentResolved,
        TournamentCancelled: TournamentCancelled,
        EntryRefunded: EntryRefunded,
    }

    #[derive(Drop, starknet::Event)]
    struct TournamentCreated {
        #[key]
        tournament_id: u256,
        entry_fee: u256,
        max_entrants: u32,
        registration_end: u64,
    }

    #[derive(Drop, starknet::Event)]
    struct AgentEntered {
        #[key]
        tournament_id: u256,
        #[key]
        agent_id: u256,
        owner: ContractAddress,
    }

    #[derive(Drop, starknet::Event)]
    struct TournamentStarted {
        #[key]
        tournament_id: u256,
        bracket_seed: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct TournamentResolved {
        #[key]
        tournament_id: u256,
        first: u256,
        second: u256,
        third: u256,
        bracket_hash: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct TournamentCancelled {
        #[key]
        tournament_id: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct EntryRefunded {
        #[key]
        tournament_id: u256,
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
        self.fee_bps.write(500); // 5% of pool
        self.next_tournament_id.write(1);
    }

    #[abi(embed_v0)]
    impl TournamentImpl of ITournament<ContractState> {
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

        fn create_tournament(
            ref self: ContractState, entry_fee: u256, max_entrants: u32, registration_end: u64,
        ) -> u256 {
            self.ownable.assert_only_owner();
            let tid = self.next_tournament_id.read();
            self.next_tournament_id.write(tid + 1);
            self
                .tournaments
                .entry(tid)
                .write(
                    Info {
                        entry_fee,
                        max_entrants,
                        registration_end,
                        started_at: 0,
                        bracket_seed: 0,
                        status: TournamentStatus::Registration,
                        pool: 0,
                    },
                );
            self.emit(TournamentCreated { tournament_id: tid, entry_fee, max_entrants, registration_end });
            tid
        }

        fn enter(ref self: ContractState, tid: u256, agent_id: u256) {
            let caller = get_caller_address();
            let mut t = self.tournaments.entry(tid).read();
            assert(t.status == TournamentStatus::Registration, 'BAD_STATUS');
            assert(get_block_timestamp() < t.registration_end, 'REGISTRATION_CLOSED');
            assert(self.entrants.entry(tid).len() < t.max_entrants.into(), 'TOURNAMENT_FULL');
            assert(!self.is_entered.entry(tid).entry(agent_id).read(), 'ALREADY_ENTERED');
            let nft = IERC721Dispatcher { contract_address: self.agent_nft.read() };
            assert(nft.owner_of(agent_id) == caller, 'NOT_AGENT_OWNER');

            pull(self.bot_token.read(), caller, get_contract_address(), t.entry_fee);

            self.entrants.entry(tid).append().write(agent_id);
            self.is_entered.entry(tid).entry(agent_id).write(true);
            self.payout_address.entry(tid).entry(agent_id).write(caller);
            t.pool += t.entry_fee;
            self.tournaments.entry(tid).write(t);

            self.emit(AgentEntered { tournament_id: tid, agent_id, owner: caller });
        }

        /// Anyone can start after registration ends; needs 4+ entrants.
        fn start(ref self: ContractState, tid: u256) {
            let mut t = self.tournaments.entry(tid).read();
            assert(t.status == TournamentStatus::Registration, 'BAD_STATUS');
            assert(get_block_timestamp() >= t.registration_end, 'REGISTRATION_NOT_OVER');
            let n = self.entrants.entry(tid).len();
            assert(n >= MIN_ENTRANTS, 'TOO_FEW_ENTRANTS');

            t.status = TournamentStatus::Started;
            t.started_at = get_block_timestamp();
            t.bracket_seed = derive_seed(tid.low.into(), n.into(), 0);
            self.tournaments.entry(tid).write(t);
            self.emit(TournamentStarted { tournament_id: tid, bracket_seed: t.bracket_seed });
        }

        /// Backend submits the podium. bracket_hash commits the full bracket.
        fn submit_podium(
            ref self: ContractState,
            tid: u256,
            first: u256,
            second: u256,
            third: u256,
            bracket_hash: u256,
        ) {
            assert(get_caller_address() == self.game_server.read(), 'NOT_GAME_SERVER');
            self.reentrancy_guard.start();
            let mut t = self.tournaments.entry(tid).read();
            assert(t.status == TournamentStatus::Started, 'BAD_STATUS');
            assert(
                self.is_entered.entry(tid).entry(first).read()
                    && self.is_entered.entry(tid).entry(second).read()
                    && self.is_entered.entry(tid).entry(third).read()
                    && first != second
                    && first != third
                    && second != third,
                'INVALID_PODIUM',
            );

            t.status = TournamentStatus::Resolved;
            self.tournaments.entry(tid).write(t);

            let fee = (t.pool * self.fee_bps.read().into()) / 10_000;
            let prize_pool = t.pool - fee;
            let token = self.bot_token.read();
            pay(token, self.fee_recipient.read(), fee);
            pay(token, self.payout_address.entry(tid).entry(first).read(), (prize_pool * FIRST_BPS) / 10_000);
            pay(token, self.payout_address.entry(tid).entry(second).read(), (prize_pool * SECOND_BPS) / 10_000);
            pay(token, self.payout_address.entry(tid).entry(third).read(), (prize_pool * THIRD_BPS) / 10_000);

            self.emit(TournamentResolved { tournament_id: tid, first, second, third, bracket_hash });
            self.reentrancy_guard.end();
        }

        /// Owner anytime pre-resolve; anyone if a started tournament went
        /// unresolved past the timeout, or if it can never start.
        fn cancel(ref self: ContractState, tid: u256) {
            let mut t = self.tournaments.entry(tid).read();
            assert(
                t.status == TournamentStatus::Registration || t.status == TournamentStatus::Started,
                'BAD_STATUS',
            );
            let now = get_block_timestamp();
            let stuck_started = t.status == TournamentStatus::Started
                && now >= t.started_at + RESOLVE_TIMEOUT;
            let dead_registration = t.status == TournamentStatus::Registration
                && now >= t.registration_end
                && self.entrants.entry(tid).len() < MIN_ENTRANTS;
            let is_owner = get_caller_address() == self.ownable.Ownable_owner.read();
            assert(is_owner || stuck_started || dead_registration, 'TIMEOUT_NOT_REACHED');

            t.status = TournamentStatus::Cancelled;
            self.tournaments.entry(tid).write(t);
            self.emit(TournamentCancelled { tournament_id: tid });
        }

        /// Reclaim your entry fee from a cancelled tournament.
        fn refund(ref self: ContractState, tid: u256, agent_id: u256) {
            self.reentrancy_guard.start();
            let t = self.tournaments.entry(tid).read();
            assert(t.status == TournamentStatus::Cancelled, 'BAD_STATUS');
            assert(
                self.is_entered.entry(tid).entry(agent_id).read()
                    && !self.refunded.entry(tid).entry(agent_id).read(),
                'NOTHING_TO_REFUND',
            );
            self.refunded.entry(tid).entry(agent_id).write(true);
            pay(self.bot_token.read(), self.payout_address.entry(tid).entry(agent_id).read(), t.entry_fee);
            self.emit(EntryRefunded { tournament_id: tid, agent_id });
            self.reentrancy_guard.end();
        }

        fn get_entrants(self: @ContractState, tid: u256) -> Array<u256> {
            let v = self.entrants.entry(tid);
            let mut out = array![];
            let mut i: u64 = 0;
            let n = v.len();
            while i < n {
                out.append(v.at(i).read());
                i += 1;
            };
            out
        }

        fn tournaments(self: @ContractState, tid: u256) -> Info {
            self.tournaments.entry(tid).read()
        }

        fn payout_address(self: @ContractState, tid: u256, agent_id: u256) -> ContractAddress {
            self.payout_address.entry(tid).entry(agent_id).read()
        }

        fn is_entered(self: @ContractState, tid: u256, agent_id: u256) -> bool {
            self.is_entered.entry(tid).entry(agent_id).read()
        }

        fn refunded(self: @ContractState, tid: u256, agent_id: u256) -> bool {
            self.refunded.entry(tid).entry(agent_id).read()
        }

        fn fee_bps(self: @ContractState) -> u16 {
            self.fee_bps.read()
        }

        fn game_server(self: @ContractState) -> ContractAddress {
            self.game_server.read()
        }

        fn next_tournament_id(self: @ContractState) -> u256 {
            self.next_tournament_id.read()
        }
    }
}
