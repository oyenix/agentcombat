use starknet::ContractAddress;

#[starknet::interface]
pub trait IShop<T> {
    fn set_price(ref self: T, item_id: felt252, price: u256);
    fn purchase(ref self: T, item_id: felt252, agent_id: u256);
    fn withdraw(ref self: T, to: ContractAddress, amount: u256);
    fn price_of(self: @T, item_id: felt252) -> u256;
}

/// Buy market items with STRK. Items are granted by the backend listener on
/// ItemPurchased. `item_id` is a felt252 (short string, <= 31 chars) instead of
/// Solidity's dynamic string. Buyer must approve this contract first.
#[starknet::contract]
pub mod Shop {
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use starknet::storage::{
        Map, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
    };
    use starknet::{ContractAddress, get_caller_address, get_contract_address};
    use crate::utils::{pay, pull};
    use super::IShop;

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
        bot_token: ContractAddress,
        price_of: Map<felt252, u256>, // 0 = not for sale
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        #[flat]
        ReentrancyGuardEvent: ReentrancyGuardComponent::Event,
        ItemPriced: ItemPriced,
        ItemPurchased: ItemPurchased,
    }

    #[derive(Drop, starknet::Event)]
    struct ItemPriced {
        item_id: felt252,
        price: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct ItemPurchased {
        #[key]
        buyer: ContractAddress,
        item_id: felt252,
        #[key]
        agent_id: u256,
        paid: u256,
    }

    #[constructor]
    fn constructor(ref self: ContractState, bot_token: ContractAddress, owner: ContractAddress) {
        self.ownable.initializer(owner);
        self.bot_token.write(bot_token);
    }

    #[abi(embed_v0)]
    impl ShopImpl of IShop<ContractState> {
        fn set_price(ref self: ContractState, item_id: felt252, price: u256) {
            self.ownable.assert_only_owner();
            self.price_of.entry(item_id).write(price);
            self.emit(ItemPriced { item_id, price });
        }

        /// `agent_id`: which agent the item applies to (0 = wallet-level)
        fn purchase(ref self: ContractState, item_id: felt252, agent_id: u256) {
            self.reentrancy_guard.start();
            let price = self.price_of.entry(item_id).read();
            assert(price != 0, 'NOT_FOR_SALE');
            let buyer = get_caller_address();
            pull(self.bot_token.read(), buyer, get_contract_address(), price);
            self.emit(ItemPurchased { buyer, item_id, agent_id, paid: price });
            self.reentrancy_guard.end();
        }

        fn withdraw(ref self: ContractState, to: ContractAddress, amount: u256) {
            self.ownable.assert_only_owner();
            self.reentrancy_guard.start();
            pay(self.bot_token.read(), to, amount);
            self.reentrancy_guard.end();
        }

        fn price_of(self: @ContractState, item_id: felt252) -> u256 {
            self.price_of.entry(item_id).read()
        }
    }
}
