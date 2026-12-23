use core::poseidon::poseidon_hash_span;
use openzeppelin_token::erc20::interface::{IERC20Dispatcher, IERC20DispatcherTrait};
use starknet::ContractAddress;

/// Minimal interface the arenas use to record results on the AgentNFT.
#[starknet::interface]
pub trait IBattleRecorder<T> {
    fn record_battle(ref self: T, token_id: u256, won: bool, xp_gained: u64);
}

/// Send `amount` of the STRK token from this contract to `to`.
pub fn pay(token: ContractAddress, to: ContractAddress, amount: u256) {
    if amount == 0 {
        return;
    }
    let ok = IERC20Dispatcher { contract_address: token }.transfer(to, amount);
    assert(ok, 'TRANSFER_FAILED');
}

/// Pull `amount` of the STRK token from `from` into `to` (needs prior approve).
pub fn pull(token: ContractAddress, from: ContractAddress, to: ContractAddress, amount: u256) {
    if amount == 0 {
        return;
    }
    let ok = IERC20Dispatcher { contract_address: token }.transfer_from(from, to, amount);
    assert(ok, 'TRANSFER_FROM_FAILED');
}

/// Pseudo-random seed from block data + caller-supplied entropy.
/// Starknet has no prevrandao; the sequencer can influence this, so it is
/// only acceptable for low-stakes rolls. For real wagers, commit-reveal or a
/// VRF (e.g. Pragma) is recommended.
pub fn derive_seed(a: felt252, b: felt252, c: felt252) -> u256 {
    let info = starknet::get_block_info().unbox();
    let tx = starknet::get_tx_info().unbox();
    let h = poseidon_hash_span(
        array![
            info.block_number.into(),
            info.block_timestamp.into(),
            info.sequencer_address.into(),
            tx.transaction_hash,
            a,
            b,
            c,
        ]
            .span(),
    );
    h.into()
}
