// Builds the published site: node lock/build.mjs <output folder>
// Every page and data file is encrypted, and each page is replaced by the password
// screen (lock/shell.html). Player photos are copied as they are. Nothing else in the
// repository is published. Any error stops the deploy, so an unlocked copy never goes out.
import { webcrypto as wc } from 'node:crypto';
import { cpSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
const out = process.argv[2];
if (!out) throw new Error('Usage: node lock/build.mjs <output folder>');

const key = JSON.parse(readFileSync(join(root, 'lock/key.json'), 'utf8'));
const pub = await wc.subtle.importKey('spki', Buffer.from(key.publicKey, 'base64'),
  { name: 'RSA-OAEP', hash: 'SHA-256' }, false, ['encrypt']);

// File layout: 256 bytes RSA-encrypted file key, 12 bytes IV, AES-GCM ciphertext.
async function encrypt(plain) {
  const raw = wc.getRandomValues(new Uint8Array(32));
  const iv = wc.getRandomValues(new Uint8Array(12));
  const aes = await wc.subtle.importKey('raw', raw, 'AES-GCM', false, ['encrypt']);
  const fileKey = await wc.subtle.encrypt({ name: 'RSA-OAEP' }, pub, raw);
  const body = await wc.subtle.encrypt({ name: 'AES-GCM', iv }, aes, plain);
  return Buffer.concat([Buffer.from(fileKey), iv, Buffer.from(body)]);
}

rmSync(out, { recursive: true, force: true });
mkdirSync(join(out, 'data'), { recursive: true });
const { publicKey, ...pageKey } = key;
const shell = readFileSync(join(root, 'lock/shell.html'), 'utf8');

const pages = readdirSync(root).filter((f) => f.endsWith('.html'));
const data = readdirSync(join(root, 'data')).filter((f) => f.endsWith('.json'));
for (const p of pages) {
  writeFileSync(join(out, p), shell.replace('__KEY__', () => JSON.stringify(pageKey)).replace('__PAGE__', () => p));
  writeFileSync(join(out, p + '.enc'), await encrypt(readFileSync(join(root, p))));
}
for (const f of data) writeFileSync(join(out, 'data', f + '.enc'), await encrypt(readFileSync(join(root, 'data', f))));
cpSync(join(root, 'img'), join(out, 'img'), { recursive: true });
writeFileSync(join(out, '.nojekyll'), '');
console.log(`Locked ${pages.length} pages and ${data.length} data files`);
