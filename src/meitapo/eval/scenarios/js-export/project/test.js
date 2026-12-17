const assert = require("node:assert");
const { slugify, capitalize } = require("./strings");

assert.strictEqual(slugify("  Hello, World! "), "hello-world");
assert.strictEqual(capitalize("meitapo"), "Meitapo");
console.log("PASS");
