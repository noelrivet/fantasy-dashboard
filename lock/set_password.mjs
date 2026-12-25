// Sets the dashboard password. Run: DASH_PASSWORD='...' node lock/set_password.mjs
// Makes a new key pair. The public key (used to lock the site on every deploy) and the
// private key (encrypted with the password) go into lock/key.json. The password itself
// is never written anywhere. Every remembered device has to enter the new password.
import { webcrypto as wc } from 'node:crypto';
import { writeFileSync } from 'node:fs';

const password = (process.env.DASH_PASSWORD || '').trim();
if (!password) throw new Error('Set DASH_PASSWORD first');
const b64 = (b) => Buffer.from(b).toString('base64');
const iterations = 1000000;
const salt = wc.getRandomValues(new Uint8Array(16));
const iv = wc.getRandomValues(new Uint8Array(12));

const pair = await wc.subtle.generateKey(
  { name: 'RSA-OAEP', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' },
  true, ['encrypt', 'decrypt']);
const base = await wc.subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveBits']);
const bits = await wc.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations }, base, 256);
const aes = await wc.subtle.importKey('raw', bits, 'AES-GCM', false, ['encrypt']);
const priv = await wc.subtle.encrypt({ name: 'AES-GCM', iv }, aes, await wc.subtle.exportKey('pkcs8', pair.privateKey));

writeFileSync(new URL('key.json', import.meta.url), JSON.stringify({
  iterations, salt: b64(salt), iv: b64(iv), privateKey: b64(priv),
  publicKey: b64(await wc.subtle.exportKey('spki', pair.publicKey)),
}, null, 1) + '\n');
console.log('Wrote lock/key.json');
