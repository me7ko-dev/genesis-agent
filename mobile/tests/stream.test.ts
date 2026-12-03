/** Временният поток не променя историята; следващ опит заменя предишния. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_EVENTS, mergeEvents, toChatItems } from '../src/lib/chat.ts';
import { MAX_PREVIEW_CHARS, nextStreamPreview } from '../src/lib/stream.ts';
import type { GenesisEvent } from '../src/lib/protocol.ts';

test('stream parts never push the conversation out of the list', () => {
  const talk = [{ seq: 1, ts: 1, type: 'user', text: 'здрасти' }];
  const parts = Array.from({ length: MAX_EVENTS + 50 }, (_, i) =>
    ({ seq: i + 2, ts: i + 2, type: 'delta', text: 'дума ', ...(i === 0 ? { start: true } : {}) }));
  const end = { seq: MAX_EVENTS + 60, ts: 9, type: 'delta_end' };
  const merged = mergeEvents(talk, [...parts, end], false);
  assert.deepEqual(merged.map((e) => e.type), ['user']);
  const fresh = mergeEvents([], [...talk, ...parts], true);
  assert.deepEqual(fresh.map((e) => e.type), ['user']);
});

const ev = (seq: number, type: string, extra: Partial<GenesisEvent> = {}): GenesisEvent =>
  ({ seq, ts: seq, type, ...extra });

test('показва текста преди края, отделно от историята и крайния отговор', () => {
  const opening = [ev(1, 'user', { text: 'Въпрос' }), ev(2, 'delta', { text: 'Чета', start: true })];
  const next = [ev(3, 'progress', { text: 'Напредък' }), ev(4, 'delta', { text: ' файла.' })];
  const initial = nextStreamPreview(null, opening, true, true);
  assert.equal(initial, 'Чета');
  const current = nextStreamPreview(initial, next, false, true);
  assert.equal(current, 'Чета файла.');
  const result = [ev(5, 'assistant', { text: 'Файлът е готов.' })];
  assert.equal(nextStreamPreview(current, result, false, true), null);
  const items = toChatItems(mergeEvents([], [...opening, ...next, ...result], true));
  assert.deepEqual(items.filter((i) => i.kind === 'assistant').map((i) => i.text), ['Файлът е готов.']);
});

test('смяна на модел и сгънат сървърен буфер заменят предишния текст', () => {
  const failover = nextStreamPreview('Стар отговор', [
    ev(3, 'delta', { text: 'Нов', start: true }), ev(4, 'delta', { text: ' отговор' }),
  ], false, true);
  assert.equal(failover, 'Нов отговор');
  assert.equal(nextStreamPreview(failover, [
    ev(5, 'delta', { text: 'Нов отговор наведнъж', start: true }),
  ], false, true), 'Нов отговор наведнъж');
});

test('след стоп, инструмент, грешка, нулиране или край не остава временен текст', () => {
  for (const type of ['delta_end', 'tool', 'error', 'cleared', 'busy']) {
    assert.equal(nextStreamPreview('Старо', [
      ev(2, type), ev(3, 'delta', { text: 'закъсняло парче' }),
    ], false, true), null, type);
  }
  assert.equal(nextStreamPreview('Старо', [], true, true), null);
  assert.equal(nextStreamPreview('Старо', [], false, false), null);
  assert.equal(nextStreamPreview('Старо', [
    ev(2, 'delta', { text: 'снимка от новия буфер', start: true }),
  ], true, true), 'снимка от новия буфер');
});

test('дългият временен текст пази края без да цепи емоджи', () => {
  const text = '😀' + 'x'.repeat(MAX_PREVIEW_CHARS - 1);
  assert.equal(nextStreamPreview(null, [ev(1, 'delta', { text, start: true })], true, true),
    '…' + 'x'.repeat(MAX_PREVIEW_CHARS - 1));
  assert.equal(nextStreamPreview(null, [ev(1, 'delta', { text: '😀' + 'x'.repeat(MAX_PREVIEW_CHARS), start: true })],
    true, true)?.length, MAX_PREVIEW_CHARS);
});
