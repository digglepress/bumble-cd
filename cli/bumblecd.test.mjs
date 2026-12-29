import { test } from 'node:test';
import assert from 'node:assert/strict';
import { BumbleCD } from './bumblecd.ts';

test('cluster status and Stack approval use separate endpoints', async t => {
  const client = new BumbleCD('https://demo.example', 'secret');
  const calls = t.mock.method(globalThis, 'fetch', async () => Response.json({}));
  await client.clusterStatus();
  await client.applyPlan(7);
  assert.equal(calls.mock.calls[0].arguments[0], 'https://demo.example/api/v1/cluster');
  const [url, options] = calls.mock.calls[1].arguments;
  assert.equal(url, 'https://demo.example/api/v1/stack-plans/7/apply');
  assert.equal(options.method, 'POST');
  assert.equal(options.body, '{}');
});

test('service pagination keeps filters and rejects redirects', async t => {
  const client = new BumbleCD('https://demo.example', 'secret');
  let page = 0;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.redirect, 'error');
    assert.equal(init.headers.Authorization, 'Bearer secret');
    assert.equal(url, 'https://demo.example/api/v1/services/?project=demo' + (page === 0 ? '' : '&after=1'));
    return Response.json({ services: [{ id: ++page }], after: page === 1 ? 1 : undefined });
  });
  assert.deepEqual(await Array.fromAsync(client.services({ project: 'demo' })), [{ id: 1 }, { id: 2 }]);
  assert.equal(JSON.stringify(client), '{}');
});

test('manual scaling is sent once and an invalid gauge is never sent', async t => {
  const client = new BumbleCD('http://localhost:8000/', 'secret');
  const calls = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.method, 'POST');
    assert.equal(url, 'http://localhost:8000/api/v1/services/4/scale');
    assert.deepEqual(JSON.parse(init.body), { replicas: 2 });
    return Response.json({}, { status: 409 });
  });
  await assert.rejects(client.scale(4, 2), /409/);
  assert.throws(() => client.signal(4, 'redis', NaN));
  assert.throws(() => client.deploy(0));
  assert.throws(() => new BumbleCD('http://demo.example', 'token'));
  assert.equal(calls.mock.callCount(), 1);
});
