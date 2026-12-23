/**
 * The Google-login wallet on Starknet.
 *
 * The wallet service derives an Argent v0.4.0 account from the player's seed.
 * On Starknet an account is a contract, so its address exists before the
 * account does: it has to be deployed once, paid from its own STRK, before
 * it can sign or send. That happens here on first use, unless the wallet
 * service has already deployed it.
 *
 * Only ever loaded with a dynamic import(): starknet.js is large, and nobody
 * else needs it.
 */
import {
  Account, CallData, RpcProvider, Signer, hash, ec, encode, type Signature, type TypedData,
} from 'starknet';
import type { Call } from './starknet';

/** Must match the wallet service's STARKNET_ACCOUNT_CLASS_HASH. */
const ARGENT_CLASS = '0x036078334509b514626504edc9fb252328d1a240e4e948bef8d0c08dff45927f';

/** Argent v0.4 wants [1 signer, type 0 = Starknet key, pubkey, r, s]. */
class ArgentSigner extends Signer {
  protected async signRaw(msgHash: string): Promise<Signature> {
    const { r, s } = ec.starkCurve.sign(msgHash, this.pk as string);
    return ['0x1', '0x0', await this.getPubKey(), encode.addHexPrefix(r.toString(16)),
      encode.addHexPrefix(s.toString(16))];
  }
}

const constructorCalldata = (pubKey: string) => CallData.compile(['0x0', pubKey, '0x1']);

export function embeddedAddress(privateKey: string): string {
  const pub = ec.starkCurve.getStarkKey(privateKey);
  return hash.calculateContractAddressFromHash(pub, ARGENT_CLASS, constructorCalldata(pub), 0);
}

export function embeddedAccount(rpcUrl: string, address: string, privateKey: string): Account {
  if (BigInt(embeddedAddress(privateKey)) !== BigInt(address)) {
    throw new Error('Your wallet key does not match its Starknet address — contact support');
  }
  return new Account({
    provider: new RpcProvider({ nodeUrl: rpcUrl }),
    address,
    signer: new ArgentSigner(privateKey),
  });
}

/** Contract errors arrive as pages of JSON; keep the reason in quotes. */
function readable(e: any): Error {
  const text = String(e?.message ?? e);
  if (/exceed balance|exceeds balance|balance is too small|insufficient/i.test(text)) {
    return new Error('Not enough STRK in your wallet for this');
  }
  const reasons = Array.from(text.matchAll(/\('([^']+)'\)/g), (m) => m[1])
    .filter((r) => !/ENTRYPOINT_FAILED|multicall-failed/.test(r));
  return new Error(reasons[0] ?? text.slice(0, 160));
}

/** Deploy the account if it isn't on-chain yet. */
export async function ensureDeployed(
  account: Account, wait: (txHash: string) => Promise<unknown>,
): Promise<void> {
  try {
    await account.provider.getClassHashAt(account.address);
    return;
  } catch (e: any) {
    if (!/contract not found/i.test(String(e?.message))) throw e;
  }
  const pub = await account.signer.getPubKey();
  try {
    const { transaction_hash } = await account.deployAccount({
      classHash: ARGENT_CLASS,
      constructorCalldata: constructorCalldata(pub),
      addressSalt: pub,
      contractAddress: account.address,
    });
    await wait(transaction_hash);
  } catch (e) {
    const err = readable(e);
    throw /Not enough STRK/.test(err.message)
      ? new Error('Add some STRK to your wallet first — it pays to set up your Starknet account')
      : err;
  }
}

export async function execute(account: Account, calls: Call[]): Promise<string> {
  try {
    const { transaction_hash } = await account.execute(calls.map((c) => ({
      contractAddress: c.contract_address, entrypoint: c.entry_point, calldata: c.calldata,
    })));
    return transaction_hash;
  } catch (e) {
    throw readable(e);
  }
}

export async function sign(account: Account, typedData: TypedData): Promise<string> {
  return ((await account.signMessage(typedData)) as string[])
    .map((x) => encode.addHexPrefix(BigInt(x).toString(16))).join(',');
}
