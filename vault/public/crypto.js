// End-to-end crypto shared by the page, the Worker and the tests (WebCrypto only).
// The vault has one ECDH P-256 key pair. Anyone holding the PUBLIC key (the cloud engine, the
// runner) can seal a new file; only the owner's browser can open it, because the private key is
// stored encrypted under a master key that the password, recovery code or passkey unwraps.
const enc = new TextEncoder(), dec = new TextDecoder(), S = crypto.subtle;
export const CHUNK = 1048576;
export const OVERHEAD = 28; // 12-byte random IV + 16-byte GCM tag
export const random = n => crypto.getRandomValues(new Uint8Array(n));
export function b64(buf) {
  const u = new Uint8Array(buf); let s = '';
  for (let i = 0; i < u.length; i += 32768) s += String.fromCharCode(...u.subarray(i, i + 32768));
  return btoa(s);
}
export const unb64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
export const hex = buf => [...new Uint8Array(buf)].map(x => x.toString(16).padStart(2, '0')).join('');
export const sha256 = async d => hex(await S.digest('SHA-256', typeof d === 'string' ? enc.encode(d) : d));

const aesKey = (raw, use = ['encrypt', 'decrypt']) => S.importKey('raw', raw, 'AES-GCM', false, use);
export const fileKeyFromRaw = raw => aesKey(raw);
export async function seal(key, data, aad) {
  const iv = random(12);
  const ct = new Uint8Array(await S.encrypt({ name: 'AES-GCM', iv, additionalData: enc.encode(aad) }, key, data));
  const out = new Uint8Array(12 + ct.length); out.set(iv); out.set(ct, 12);
  return out;
}
export async function open(key, data, aad) {
  const u = new Uint8Array(data);
  return new Uint8Array(await S.decrypt({ name: 'AES-GCM', iv: u.subarray(0, 12), additionalData: enc.encode(aad) }, key, u.subarray(12)));
}
export const sealJSON = async (key, obj, aad) => b64(await seal(key, enc.encode(JSON.stringify(obj)), aad));
export const openJSON = async (key, s, aad) => JSON.parse(dec.decode(await open(key, unb64(s), aad)));

async function hkdf(ikm, salt, info) {
  const k = await S.importKey('raw', ikm, 'HKDF', false, ['deriveBits']);
  return new Uint8Array(await S.deriveBits({ name: 'HKDF', hash: 'SHA-256', salt, info: enc.encode(info) }, k, 256));
}
const EC = { name: 'ECDH', namedCurve: 'P-256' };
async function wrapKeyFor(privateKey, peerRaw, ephRaw) {
  const peer = await S.importKey('raw', peerRaw, EC, false, []);
  const shared = new Uint8Array(await S.deriveBits({ name: 'ECDH', public: peer }, privateKey, 256));
  return aesKey(await hkdf(shared, ephRaw, 'vault-file-key-v1'));
}
// Sealed file key: ephemeral public key (65) || iv (12) || ciphertext+tag (48)
export async function wrapFileKey(pubB64, raw) {
  const eph = await S.generateKey(EC, true, ['deriveBits']);
  const ephRaw = new Uint8Array(await S.exportKey('raw', eph.publicKey));
  const box = await seal(await wrapKeyFor(eph.privateKey, unb64(pubB64), ephRaw), raw, 'file-key');
  const out = new Uint8Array(65 + box.length); out.set(ephRaw); out.set(box, 65);
  return b64(out);
}
export async function unwrapFileKey(privateKey, wrapped) {
  const u = unb64(wrapped), ephRaw = u.slice(0, 65);
  return open(await wrapKeyFor(privateKey, ephRaw, ephRaw), u.subarray(65), 'file-key');
}

// ---- owner side: master key, unlock methods, private key ----
export const PBKDF2_ITER = 600000;
async function secretToKeys(secret, salt) { // two independent keys: one proves identity, one decrypts
  return { auth: b64(await hkdf(secret, salt, 'vault-auth-v1')), kek: await aesKey(await hkdf(secret, salt, 'vault-kek-v1')) };
}
export async function passwordKeys(password, saltB64, iter) {
  const salt = unb64(saltB64);
  const k = await S.importKey('raw', enc.encode(password.normalize('NFKC')), 'PBKDF2', false, ['deriveBits']);
  return secretToKeys(new Uint8Array(await S.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: iter }, k, 256)), salt);
}
const A32 = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789';
export const newRecoveryCode = () => [...random(32)].map(x => A32[x & 31]).join('').match(/.{4}/g).join('-'); // 160 bits
export const recoveryKeys = (code, saltB64) =>
  secretToKeys(enc.encode(code.toUpperCase().replace(/[^A-Z0-9]/g, '')), unb64(saltB64));
export const prfKeys = (prfOutput, saltB64) => secretToKeys(new Uint8Array(prfOutput), unb64(saltB64));

export async function newVaultKeys() {
  const master = random(32), pair = await S.generateKey(EC, true, ['deriveBits']);
  const mk = await aesKey(master);
  return {
    master, pub: b64(await S.exportKey('raw', pair.publicKey)),
    priv: b64(await seal(mk, new Uint8Array(await S.exportKey('pkcs8', pair.privateKey)), 'private-key')),
  };
}
export const wrapMaster = async (kek, master) => b64(await seal(kek, master, 'master-key'));
export const unwrapMaster = (kek, s) => open(kek, unb64(s), 'master-key');
export async function openVault(master, privB64) {
  const mk = await aesKey(master);
  return { mk, priv: await S.importKey('pkcs8', await open(mk, unb64(privB64), 'private-key'), EC, false, ['deriveBits']) };
}
