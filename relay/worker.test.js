import {test} from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import worker, {SessionMailbox} from './worker.js';

const fixture = () => {
  const database = new DatabaseSync(':memory:');
  const mailbox = new SessionMailbox({storage: {sql: {exec(query, ...bindings) {
    const statement = database.prepare(query);
    const rows = /^SELECT/.test(query) ? statement.all(...bindings) : (statement.run(...bindings), []);
    return {toArray: () => rows};
  }}}});
  const post = async (action, body = {}) => {
    const response = await mailbox.fetch(new Request('https://test/' + action, {method: 'POST', body: JSON.stringify(body)}));
    return {status: response.status, ...await response.json()};
  };
  return {post, database};
};

test('commands claimed once, completion idempotent, restart never replays', async () => {
  const {post} = fixture();
  assert.equal((await post('status')).online, false);
  assert.equal((await post('submit', {id:'edit',instance:'a',method:'get_context',params:{}})).status, 409);
  await post('start', {instance:'a'});
  assert.equal((await post('start', {instance:'b'})).status, 409);
  await post('submit', {id:'edit',instance:'a',method:'get_context',params:{}});
  assert.equal((await post('poll', {instance:'a'})).job.id, 'edit');
  assert.equal((await post('poll', {instance:'a'})).job, null);
  await post('complete', {id:'edit', instance:'a', response:{ok:true,result:{value:12}}});
  await post('complete', {id:'edit', instance:'a', response:{ok:true,result:{value:99}}});
  assert.equal((await post('result', {id:'edit'})).response.result.value, 12);
  await post('submit', {id:'queued',instance:'a',method:'get_context',params:{}});
  await post('stop', {instance:'a'});
  await post('start', {instance:'b'});
  assert.equal((await post('poll', {instance:'b'})).job, null);
  assert.equal((await post('result', {id:'queued'})).status, 'expired');
  assert.equal((await post('complete', {id:'edit', instance:'a', response:{ok:true,result:{}}})).status, 409);
});

test('queue expiry and structured oversize results', async () => {
  const {post,database} = fixture();
  await post('start', {instance:'a'});
  await post('submit', {id:'expires',instance:'a',method:'get_context',params:{}});
  const row = JSON.parse(database.prepare('SELECT data FROM jobs WHERE id = ?').get('expires').data);
  row.expires = 0;
  database.prepare('UPDATE jobs SET data = ? WHERE id = ?').run(JSON.stringify(row), 'expires');
  assert.equal((await post('poll', {instance:'a'})).job, null);
  assert.equal((await post('result', {id:'expires'})).status, 'expired');
  await post('submit', {id:'large',instance:'a',method:'get_context',params:{}});
  await post('poll', {instance:'a'});
  await post('complete', {id:'large',instance:'a',response:{ok:true,result:'a'.repeat(1000001)}});
  assert.equal((await post('result', {id:'large'})).response.ok, false);
});

test('controller and agent secrets gate distinct routes', async () => {
  const {post} = fixture();
  const env = {CONTROLLER_TOKEN:'controller',AGENT_TOKEN:'agent', SESSIONS:{idFromName:()=>0,get:()=>({fetch: async request => {
    const action = new URL(request.url).pathname.slice(1);
    const response = await post(action, await request.json());
    return Response.json(response, {status: response.status});
  }})}};
  const request = (action, token) => new Request('https://relay/sessions/studio/' + action, {method:'POST',headers:{Authorization:'Bearer '+token},body:'{}'});
  assert.equal((await worker.fetch(request('status','agent'),env)).status,401);
  assert.equal((await worker.fetch(request('poll','controller'),env)).status,401);
  assert.equal((await worker.fetch(request('status','controller'),env)).status,200);
});

test('claimed commands become lost when their Houdini stops or restarts (T27)', async () => {
  const {post} = fixture();
  await post('start', {instance:'a'});
  await post('submit', {id:'long',instance:'a',method:'edit',params:{}});
  await post('poll', {instance:'a'});
  assert.equal((await post('result', {id:'long'})).status, 'claimed');
  await post('stop', {instance:'a'});
  assert.equal((await post('result', {id:'long'})).status, 'lost');
});

test('finished results are kept for an hour and make room when the mailbox is full', async () => {
  const {post,database} = fixture();
  await post('start', {instance:'a'});
  for (let i = 0; i < 130; i++) {
    const id = 'job' + i;
    assert.equal((await post('submit', {id,instance:'a',method:'get_context',params:{}})).ok, true);
    await post('poll', {instance:'a'});
    await post('complete', {id,instance:'a',response:{ok:true,result:i}});
  }
  assert.equal((await post('result', {id:'job0'})).status, 404);
  assert.equal((await post('result', {id:'job129'})).response.result, 129);
  const row = JSON.parse(database.prepare('SELECT data FROM jobs WHERE id = ?').get('job129').data);
  row.created = Date.now() - 3600001;
  database.prepare('UPDATE jobs SET data = ?, created = ? WHERE id = ?').run(JSON.stringify(row), row.created, 'job129');
  assert.equal((await post('result', {id:'job129'})).status, 404);
});

test('token comparison rejects prefixes and longer values', async () => {
  const env = {CONTROLLER_TOKEN:'controller',AGENT_TOKEN:'agent',SESSIONS:{idFromName:()=>0,get:()=>({fetch:async()=>Response.json({ok:true})})}};
  const request = token => new Request('https://relay/sessions/studio/status', {method:'POST',headers:{Authorization:token},body:'{}'});
  assert.equal((await worker.fetch(request('Bearer controlle'),env)).status,401);
  assert.equal((await worker.fetch(request('Bearer controllerX'),env)).status,401);
  assert.equal((await worker.fetch(request(null),env)).status,401);
  assert.equal((await worker.fetch(request('Bearer controller'),env)).status,200);
});
