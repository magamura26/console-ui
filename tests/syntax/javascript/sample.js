#!/usr/bin/env node
// sample.js: exercises every state of the JavaScript definition
'use strict';

/**
 * Adds two numbers.
 * @param {number} a first operand
 * @param {Array<string>} rest the others
 * @returns {number} the sum
 */
function add(a, b = 0x1F, ...rest) {
  return a + b + rest.length;
}

/* a block comment
   spanning two lines */
const PI = 3.14159, SMALL = .5e-3, BIG = 1_000_000n, MASK = 0b1010 | 0o17;
let name = "double \"quoted\" é \x41 \n", other = 'single \' quote';
var undefinedValue = undefined, nothing = null, flag = true || false;

class Shape extends Base {
  static count = 0;
  #secret = 1;
  constructor(name) {
    super(name);
    this.name = name;
  }
  get area() { return 0; }
  describe() {
    return `Shape ${this.name} has area ${this.area.toFixed(2)}`;
  }
}

function* counter(limit) {
  for (let i = 0; i < limit; i++) yield i;
}

const greeting = `Hello, ${user.first} ${user.last}!
  total: ${items.reduce((sum, { price }) => sum + price, 0)}
  nested: ${ok ? `yes ${count > 1 ? `many` : `one`}` : 'no'}
  object: ${JSON.stringify({ a: 1, b: { c: 2 } })} done \${not interpolated} \`tick\``;

const re1 = /ab+c/gi.test(input);
const re2 = input.replace(/[/\]]+\d{2,}\\/g, '-');
const re3 = (/^\s*#.*$/u);
let half = total / 2 / count;
if (/^https?:\/\//.test(url) && !/\.js$/.test(url)) { half = a / b; }
const parts = path.split(/[\\/]/), n = x ? /a/ : /b/;

async function main() {
  try {
    const res = await fetch("https://example.com/api", { method: 'POST' });
    const data = await res.json();
    console.log(data?.items?.[0] ?? [...parts, ...Object.keys(data)]);
  } catch (err) {
    throw new TypeError(err.message);
  } finally {
    setTimeout(() => process.exit(0), 100);
  }
}

const obj = { key: 'value', fn() { return typeof key === 'string'; }, [computed]: 1 };
switch (obj.key) {
  case 'value': break;
  default: delete obj.key;
}
do { half--; } while (half > 0);
export default main;
import { readFile } from 'fs';
module.exports = { add, Shape, PI };
