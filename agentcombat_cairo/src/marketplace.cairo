use starknet::ContractAddress;

#[derive(Copy, Drop, Serde, starknet::Store)]
pub struct Listing {
    pub seller: ContractAddress,
    pub price: u256,
}

#[starknet::interface]
pub trait IMarketplace<T> {
    fn set_fee(ref self: T, bps: u16, recipient: ContractAddress);
    fn list(ref self: T, token_id: u256, price: u256);
    fn delist(ref self: T, token_id: u256);
    fn buy(ref self: T, token_id: u256);
    fn listings(self: @T, token_id: u256) -> Listing;
    fn fee_bps(self: @T) -> u16;
    fn fee_recipient(self: @T) -> ContractAddress;
}

/// Fixed-price listings for Agent NFTs, paid in STRK (ERC20).
/// Approval-based (no escrow). Buyer must approve this contract for `price` STRK.
#[starknet::contract]
pub mod Marketplace {
    use core::num::traits::Zero;
    use openzeppelin_access::ownable::OwnableComponent;
    use openzeppelin_security::reentrancyguard::ReentrancyGuardComponent;
    use openzeppelin_token::erc721::interface::{IERC721Dispatcher, IERC721DispatcherTrait};
    use starknet::storage::{
        Map, StoragePathEntry, StoragePointerReadAccess, StoragePointerWriteAccess,
    };
    use starknet::{ContractAddress, get_caller_address, get_contract_address};
    use crate::utils::pull;
    use super::{IMarketplace, Listing};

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
        fee_recipient: ContractAddress,
        fee_bps: u16,
        listings: Map<u256, Listing>,
    }

    #[event]
    #[derive(Drop, starknet::Event)]
    enum Event {
        #[flat]
        OwnableEvent: OwnableComponent::Event,
        #[flat]
        ReentrancyGuardEvent: ReentrancyGuardComponent::Event,
        Listed: Listed,
        Delisted: Delisted,
        Sold: Sold,
    }

    #[derive(Drop, starknet::Event)]
    struct Listed {
        #[key]
        token_id: u256,
        #[key]
        seller: ContractAddress,
        price: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct Delisted {
        #[key]
        token_id: u256,
    }

    #[derive(Drop, starknet::Event)]
    struct Sold {
        #[key]
        token_id: u256,
        #[key]
        seller: ContractAddress,
        #[key]
        buyer: ContractAddress,
        price: u256,
    }

    #[constructor]
    fn constructor(
        ref self: ContractState,
        nft: ContractAddress,
        bot_token: ContractAddress,
        owner: ContractAddress,
    ) {
        self.ownable.initializer(owner);
        self.agent_nft.write(nft);
        self.bot_token.write(bot_token);
        self.fee_recipient.write(owner);
        self.fee_bps.write(250); // 2.5%
    }

    #[abi(embed_v0)]
    impl MarketplaceImpl of IMarketplace<ContractState> {
        fn set_fee(ref self: ContractState, bps: u16, recipient: ContractAddress) {
            self.ownable.assert_only_owner();
            assert(bps <= 1000, 'FEE_TOO_HIGH');
            self.fee_bps.write(bps);
            self.fee_recipient.write(recipient);
        }

        fn list(ref self: ContractState, token_id: u256, price: u256) {
            let caller = get_caller_address();
            let nft = IERC721Dispatcher { contract_address: self.agent_nft.read() };
            assert(nft.owner_of(token_id) == caller, 'NOT_OWNER');
            let this = get_contract_address();
            assert(
                nft.get_approved(token_id) == this || nft.is_approved_for_all(caller, this),
                'NOT_APPROVED',
            );
            self.listings.entry(token_id).write(Listing { seller: caller, price });
            self.emit(Listed { token_id, seller: caller, price });
        }

        fn delist(ref self: ContractState, token_id: u256) {
            let l = self.listings.entry(token_id).read();
            assert(l.seller == get_caller_address(), 'NOT_SELLER');
            self.listings.entry(token_id).write(Listing { seller: Zero::zero(), price: 0 });
            self.emit(Delisted { token_id });
        }

        fn buy(ref self: ContractState, token_id: u256) {
            self.reentrancy_guard.start();
            let buyer = get_caller_address();
            let l = self.listings.entry(token_id).read();
            assert(!l.seller.is_zero(), 'NOT_LISTED');

            let nft = IERC721Dispatcher { contract_address: self.agent_nft.read() };
            // Stale-listing protection: seller must still own it.
            assert(nft.owner_of(token_id) == l.seller, 'NOT_LISTED');

            self.listings.entry(token_id).write(Listing { seller: Zero::zero(), price: 0 });

            let token = self.bot_token.read();
            let fee = (l.price * self.fee_bps.read().into()) / 10_000;
            pull(token, buyer, self.fee_recipient.read(), fee);
            pull(token, buyer, l.seller, l.price - fee);
            nft.transfer_from(l.seller, buyer, token_id);

            self.emit(Sold { token_id, seller: l.seller, buyer, price: l.price });
            self.reentrancy_guard.end();
        }

        fn listings(self: @ContractState, token_id: u256) -> Listing {
            self.listings.entry(token_id).read()
        }

        fn fee_bps(self: @ContractState) -> u16 {
            self.fee_bps.read()
        }

        fn fee_recipient(self: @ContractState) -> ContractAddress {
            self.fee_recipient.read()
        }
    }
}
