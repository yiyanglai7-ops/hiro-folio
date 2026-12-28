// 把 private/story.json 加密成 dist/story.enc
// 用法：node tools/encrypt_story.mjs <输入> <输出> <密码>
import crypto from 'node:crypto';
import fs from 'node:fs';

const [src, dst, pass] = process.argv.slice(2);
if (!src || !dst || !pass) {
  console.error('用法: node encrypt_story.mjs <in.json> <out.enc> <password>');
  process.exit(1);
}

const raw = JSON.parse(fs.readFileSync(src, 'utf8'));
delete raw.password;           // 密码不进密文
const plain = Buffer.from(JSON.stringify(raw), 'utf8');

const salt = crypto.randomBytes(16);
const iv = crypto.randomBytes(12);
const key = crypto.createHash('sha256').update(pass + '|' + salt.toString('base64')).digest();
const cipher = crypto.createCipheriv('aes-256-gcm', key, iv);
const enc = Buffer.concat([cipher.update(plain), cipher.final()]);
const tag = cipher.getAuthTag();

const out = {
  v: 1,
  alg: 'SHA256/AES-256-GCM',
  salt: salt.toString('base64'),
  iv: iv.toString('base64'),
  data: Buffer.concat([enc, tag]).toString('base64'),
};
fs.writeFileSync(dst, JSON.stringify(out));
console.log('encrypted ->', dst, (fs.statSync(dst).size / 1024).toFixed(1) + 'KB');
