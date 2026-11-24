'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const h = require('../ui/history.js');
test('migrates v1 history and excludes damaged entries and URL credentials', () => {
  const items = h.normalize([null, {url:'https://host/room?jwt=secret#password', time:1}, {url:'https://host/room',time:2}, {url:'javascript:alert(1)',time:1}, {url:'https://user:password@host/room',time:1}, {url:'https://host/other',time:Infinity}, {url:'https://host/date',time:1e30}, {url:'https://host/',time:1}]);
  assert.deepEqual(items, [{url:'https://host/room',time:1,name:''}]);
  assert.deepEqual(h.normalize({}), []);
});
test('upsert keeps name, removes duplicates and limits history to 30', () => {
  let items = [];
  for(let i = 0; i < 40; i++) items = h.upsert(items, 'https://host/room'+i, 'Название '+i, i);
  assert.equal(items.length, 30);
  items = h.upsert(items, items[10].url, 'Повторный разговор', 50);
  assert.equal(items.length, 30); assert.equal(items[0].time, 50); assert.equal(items[0].name, 'Повторный разговор');
  assert.equal(new Set(items.map(item => item.url)).size, 30);
});
test('titles are readable and user names stay plain data', () => {
  assert.equal(h.title({url:'https://host/VoiceMind-'+'a'.repeat(32),time:1,name:'Занятие с Сашей'}), 'Занятие с Сашей');
  assert.match(h.title({url:'https://host/VoiceMind-'+'a'.repeat(32),time:1}), /^Разговор /);
  assert.equal(h.title({url:'https://host/%D0%A3%D1%80%D0%BE%D0%BA',time:1}), 'Урок');
  assert.equal(h.normalize([{url:'https://host/room',time:1,name:'x'.repeat(100)}])[0].name.length, 80);
});
