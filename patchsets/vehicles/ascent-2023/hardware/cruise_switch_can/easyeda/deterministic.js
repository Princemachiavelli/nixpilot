'use strict';
// Loaded before the converter: the same KiCad files must give the same EasyEDA file.
// The converter makes its IDs with crypto.randomBytes and writes the time of the conversion.
const crypto = require('node:crypto');

let count = 0;
crypto.randomBytes = (size) => {
  count += 1;
  return crypto.createHash('sha512').update(`cruise_switch_can ${count}`).digest().subarray(0, size);
};

const TIME = Date.UTC(2026, 0, 1);
globalThis.Date = class extends Date {
  constructor(...args) {
    super(...(args.length ? args : [TIME]));
  }

  static now() {
    return TIME;
  }
};
Math.random = () => {
  throw new Error('deterministic.js: the converter now uses Math.random');
};
