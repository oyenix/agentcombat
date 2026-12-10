use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, PartialEq, Default, starknet::Store)]
pub enum Personality {
    #[default]
    Aggressive,
    Defensive,
    Tactical,
}

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Agent {
    pub attack: u16,
    pub defense: u16,
    pub speed: u16,
    pub intelligence: u16,
    pub level: u16,
    pub wins: u32,
    pub losses: u32,
    pub experience: u64,
    pub last_battle_at: u64,
    pub personality: Personality,
    pub tier: u8 // 1 Basic, 2 Advanced, 3 Elite
}

#[starknet::interface]
pub trait IAgentNFT<T> {
    fn mint_agent(ref self: T, name: ByteArray, personality: Personality) -> u256;
    fn record_battle(ref self: T, token_id: u256, won: bool, xp_gained: u64);
    fn set_arena(ref self: T, arena: ContractAddress, authorized: bool);
    fn set_base_uri(ref self: T, base_uri: ByteArray);
    fn get_agent(self: @T, token_id: u256) -> (Agent, ByteArray);
    fn agents(self: @T, token_id: u256) -> Agent;
    fn agent_names(self: @T, token_id: u256) -> ByteArray;
    fn agent_count(self: @T, owner: ContractAddress) -> u256;
    fn is_arena(self: @T, arena: ContractAddress) -> bool;
    fn next_token_id(self: @T) -> u256;
}

#[starknet::contract]
pub mod AgentNFT {
    use core::num::traits::Zero;
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_introspection::src5::SRC5Component;
    use openzeppelin_token::erc721::ERC721Component;
    use starknet::storage::{
        Map, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
    };
    use starknet::{ContractAddress, get_block_timestamp, get_caller_address};
    use crate::utils::derive_seed;
    use super::{Agent, IAgentNFT, Personality};

    const MAX_AGENTS_PER_WALLET: u256 = 5;
    const XP_PER_LEVEL: u64 = 500;
    const TIER2_WINS: u32 = 25;
    const TIER3_WINS: u32 = 60;

    component!(path: ERC721Component, storage: erc721, event: ERC721Event);
    component!(path: SRC5Component, storage: src5, event: SRC5Event);
    component!(path: OwnableComponent, storage: ownable, event: OwnableEvent);

    #[abi(embed_v0)]
    impl ERC721MixinImpl = ERC721Component::ERC721MixinImpl<ContractState>;
    impl ERC721InternalImpl = ERC721Component::InternalImpl<ContractState>;
    #[abi(embed_v0)]
    impl OwnableMixinImpl = OwnableComponent::OwnableMixinImpl<ContractState>;
    impl OwnableInternalImpl = OwnableComponent::InternalImpl<ContractState>;

    #[storage]
    struct Storage {
        #[substorage(v0)]
        erc721: ERC721Component::Storage,
        #[substorage(v0)]
        src5: SRC5Component::Storage,
        #[substorage(v0)]
        ownable: OwnableComponent::Storage,
        next_token_id: u256,
        agents: Map<u256, Agent>,
        agent_count: Map<ContractAddress, u256>,
        agent_names: Map<u256, ByteArray>,
        /// Contracts allowed to record battle outcomes (BattleArena, League...)
        arenas: Map<ContractAddress, bool>,
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        ERC721Event: ERC721Component::Event,
        #[flat]
        SRC5Event: SRC5Component::Event,
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        AgentMinted: AgentMinted,
        AgentLeveledUp: AgentLeveledUp,
        AgentEvolved: AgentEvolved,
        BattleRecorded: BattleRecorded,
        ArenaUpdated: ArenaUpdated,
    }

    #[derive(Drop, starknet::Event)]
    struct AgentMinted {
        #[key]
        token_id: u256,
        #[key]
        owner: ContractAddress,
        name: ByteArray,
        personality: Personality,
        attack: u16,
        defense: u16,
        speed: u16,
        intelligence: u16,
    }

    #[derive(Drop, starknet::Event)]
    struct AgentLeveledUp {
        #[key]
        token_id: u256,
        new_level: u16,
    }

    #[derive(Drop, starknet::Event)]
    struct AgentEvolved {
        #[key]
        token_id: u256,
        new_tier: u8,
    }

    #[derive(Drop, starknet::Event)]
    struct BattleRecorded {
        #[key]
        token_id: u256,
        won: bool,
        xp_gained: u64,
    }

    #[derive(Drop, starknet::Event)]
    struct ArenaUpdated {
        #[key]
        arena: ContractAddress,
        authorized: bool,
    }

    /// Keeps the per-wallet count accurate on mint / transfer / burn.
    impl ERC721HooksImpl of ERC721Component::ERC721HooksTrait<ContractState> {
        fn before_update(
            ref self: ERC721Component::ComponentState<ContractState>,
            to: ContractAddress,
            token_id: u256,
            auth: ContractAddress,
        ) {
            let from = self._owner_of(token_id);
            let mut contract = self.get_contract_mut();
            if !from.is_zero() {
                let c = contract.agent_count.entry(from).read();
                contract.agent_count.entry(from).write(c - 1);
            }
            if !to.is_zero() {
                let c = contract.agent_count.entry(to).read();
                contract.agent_count.entry(to).write(c + 1);
            }
        }
    }

    // NOTE: pass `owner` explicitly — via the UDC, the caller is the UDC itself.
    #[constructor]
    fn constructor(ref self: ContractState, base_uri: ByteArray, owner: ContractAddress) {
        self.erc721.initializer("Agent Arena Fighter", "AGENT", base_uri);
        self.ownable.initializer(owner);
        self.next_token_id.write(1);
    }

    #[abi(embed_v0)]
    impl AgentNFTImpl of IAgentNFT<ContractState> {
        fn set_arena(ref self: ContractState, arena: ContractAddress, authorized: bool) {
            self.ownable.assert_only_owner();
            self.arenas.entry(arena).write(authorized);
            self.emit(ArenaUpdated { arena, authorized });
        }

        fn set_base_uri(ref self: ContractState, base_uri: ByteArray) {
            self.ownable.assert_only_owner();
            self.erc721._set_base_uri(base_uri);
        }

        /// Mint a new agent with pseudo-random base stats (see derive_seed caveat).
        fn mint_agent(ref self: ContractState, name: ByteArray, personality: Personality) -> u256 {
            let caller = get_caller_address();
            assert(self.agent_count.entry(caller).read() < MAX_AGENTS_PER_WALLET, 'MAX_AGENTS_REACHED');
            assert(name.len() <= 32, 'NAME_TOO_LONG');

            let token_id: u256 = self.next_token_id.read();
            self.next_token_id.write(token_id + 1);

            let seed = derive_seed(caller.into(), token_id.low.into(), 0);

            // Base stats: 40-90 each, with a personality-flavored bonus.
            let mut atk: u16 = (40 + seed % 51).try_into().unwrap();
            let mut def: u16 = (40 + (seed / 0x10000) % 51).try_into().unwrap();
            let spd: u16 = (40 + (seed / 0x100000000) % 51).try_into().unwrap();
            let mut intel: u16 = (40 + (seed / 0x1000000000000) % 51).try_into().unwrap();

            match personality {
                Personality::Aggressive => atk += 10,
                Personality::Defensive => def += 10,
                Personality::Tactical => intel += 10,
            }

            self
                .agents
                .entry(token_id)
                .write(
                    Agent {
                        attack: atk,
                        defense: def,
                        speed: spd,
                        intelligence: intel,
                        level: 1,
                        wins: 0,
                        losses: 0,
                        experience: 0,
                        last_battle_at: 0,
                        personality,
                        tier: 1,
                    },
                );
            self.agent_names.entry(token_id).write(name.clone());

            // agent_count is incremented by the before_update hook.
            self.erc721.mint(caller, token_id);

            self
                .emit(
                    AgentMinted {
                        token_id,
                        owner: caller,
                        name,
                        personality,
                        attack: atk,
                        defense: def,
                        speed: spd,
                        intelligence: intel,
                    },
                );
            token_id
        }

        /// Called by arenas after a verified battle result.
        fn record_battle(ref self: ContractState, token_id: u256, won: bool, xp_gained: u64) {
            assert(self.arenas.entry(get_caller_address()).read(), 'NOT_ARENA');
            let mut a = self.agents.entry(token_id).read();
            assert(a.level != 0, 'AGENT_DOES_NOT_EXIST');

            a.experience += xp_gained;
            a.last_battle_at = get_block_timestamp();
            if won {
                a.wins += 1;
            } else {
                a.losses += 1;
            }

            // Level up: +1 level per XP_PER_LEVEL, stat bumps on level-up.
            let target_level: u16 = (1 + a.experience / XP_PER_LEVEL).try_into().unwrap();
            if target_level > a.level {
                let gained: u16 = target_level - a.level;
                a.level = target_level;
                a.attack += 2 * gained;
                a.defense += 2 * gained;
                a.speed += gained;
                a.intelligence += gained;
                self.emit(AgentLeveledUp { token_id, new_level: target_level });
            }

            // Evolution: milestones unlock ability tiers.
            let mut target_tier: u8 = 1;
            if a.wins >= TIER3_WINS {
                target_tier = 3;
            } else if a.wins >= TIER2_WINS {
                target_tier = 2;
            }
            if target_tier > a.tier {
                a.tier = target_tier;
                a.intelligence += 5;
                self.emit(AgentEvolved { token_id, new_tier: target_tier });
            }

            self.agents.entry(token_id).write(a);
            self.emit(BattleRecorded { token_id, won, xp_gained });
        }

        fn get_agent(self: @ContractState, token_id: u256) -> (Agent, ByteArray) {
            let a = self.agents.entry(token_id).read();
            assert(a.level != 0, 'AGENT_DOES_NOT_EXIST');
            (a, self.agent_names.entry(token_id).read())
        }

        fn agents(self: @ContractState, token_id: u256) -> Agent {
            self.agents.entry(token_id).read()
        }

        fn agent_names(self: @ContractState, token_id: u256) -> ByteArray {
            self.agent_names.entry(token_id).read()
        }

        fn agent_count(self: @ContractState, owner: ContractAddress) -> u256 {
            self.agent_count.entry(owner).read()
        }

        fn is_arena(self: @ContractState, arena: ContractAddress) -> bool {
            self.arenas.entry(arena).read()
        }

        fn next_token_id(self: @ContractState) -> u256 {
            self.next_token_id.read()
        }
    }
}
