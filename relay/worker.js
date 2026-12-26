// A single persistent mailbox per named Houdini session. Commands are claimed once.
const reply = (value, status = 200) => Response.json(value, {status});
const fail = (message, status = 400) => reply({ok: false, error: {type: 'RelayError', message}}, status);
const validId = value => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,80}$/.test(value);
// Finished results stay readable for an hour (T27); a claimed command is kept for a day.
const FINISHED_RETENTION_MS = 3600000;
const CLAIMED_RETENTION_MS = 86400000;
const FINISHED = ['complete', 'expired', 'lost'];
// Constant-time comparison: no early exit on the first differing byte.
const sameSecret = (given, expected) => {
  const a = new TextEncoder().encode(given || ''), b = new TextEncoder().encode(expected);
  let difference = a.length ^ b.length;
  for (let i = 0; i < b.length; i++) difference |= (a[i] ?? 0) ^ b[i];
  return difference === 0;
};

export default {
  async fetch(request, env) {
    const match = new URL(request.url).pathname.match(/^\/sessions\/([a-zA-Z0-9_-]{1,80})\/(status|submit|result|start|poll|complete|stop)$/);
    if (!match || request.method !== 'POST') return fail('Unknown endpoint', 404);
    const agentRoute = ['start', 'poll', 'complete', 'stop'].includes(match[2]);
    const secret = agentRoute ? env.AGENT_TOKEN : env.CONTROLLER_TOKEN;
    if (!secret || !sameSecret(request.headers.get('Authorization'), `Bearer ${secret}`)) return fail('Invalid relay token', 401);
    const raw = await request.text();
    if (new TextEncoder().encode(raw).length > 4 * 1024 * 1024) return fail('Message exceeds 4 MiB', 413);
    try { JSON.parse(raw); } catch { return fail('Invalid JSON'); }
    const id = env.SESSIONS.idFromName(match[1]);
    return env.SESSIONS.get(id).fetch(new Request(`https://mailbox/${match[2]}`, {method: 'POST', body: raw}));
  }
};

export class SessionMailbox {
  constructor(ctx) {
    this.sql = ctx.storage.sql;
    this.sql.exec('CREATE TABLE IF NOT EXISTS mailbox (id INTEGER PRIMARY KEY, data TEXT NOT NULL)');
    this.sql.exec('CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, data TEXT NOT NULL, created INTEGER NOT NULL)');
  }
  async fetch(request) {
    const body = await request.json();
    if (!body || typeof body !== 'object' || Array.isArray(body)) return fail('Expected an object');
    const action = new URL(request.url).pathname.slice(1);
    // No await between loading and committing state: other requests cannot interleave a claim.
    const rows = this.sql.exec('SELECT data FROM mailbox WHERE id = 1').toArray();
    const state = rows.length ? JSON.parse(rows[0].data) : {agent: null};
    const now = Date.now();
    this.sql.exec('DELETE FROM jobs WHERE created < ?', now - CLAIMED_RETENTION_MS);
    const stored = this.sql.exec('SELECT id, data FROM jobs ORDER BY created').toArray();
    const previous = new Map(stored.map(row => [row.id, row.data]));
    state.jobs = stored.map(row => JSON.parse(row.data));
    const removed = [];
    state.jobs = state.jobs.filter(job => {
      const keep = job.status === 'claimed' || job.created >= now - FINISHED_RETENTION_MS;
      if (!keep) removed.push(job.id);
      return keep;
    });
    // A command claimed by a Houdini that has since restarted or stopped will never report back.
    const loseClaimed = instance => {
      for (const job of state.jobs) if (job.status === 'claimed' && job.instance !== instance) job.status = 'lost';
    };
    for (const job of state.jobs) {
      if (job.status === 'queued' && job.expires <= now) job.status = 'expired';
    }
    const online = state.agent && state.agent.seen + 15000 > now;
    let response;
    if (action === 'start') {
      if (!validId(body.instance)) return fail('Invalid instance');
      // Retries of the same start are harmless. A second Houdini must wait for Stop/offline.
      if (online && state.agent.instance !== body.instance) return fail('Another Houdini is connected. Stop it first.', 409);
      state.agent = {instance: body.instance, seen: now};
      for (const job of state.jobs) if (job.status === 'queued' && job.instance !== body.instance) job.status = 'expired';
      loseClaimed(body.instance);
      response = {ok: true};
    } else if (action === 'status') {
      response = {ok: true, online: Boolean(online), instance: online ? state.agent.instance : null};
    } else if (action === 'submit') {
      if (!validId(body.id) || typeof body.method !== 'string' || !body.params || typeof body.params !== 'object' || Array.isArray(body.params)) return fail('Invalid command');
      const existing = state.jobs.find(job => job.id === body.id);
      if (existing) response = {ok: true, id: existing.id, status: existing.status};
      else {
        if (!online || body.instance !== state.agent.instance) return fail('Studio Houdini is offline or has restarted', 409);
        if (state.jobs.filter(job => ['queued', 'claimed'].includes(job.status)).length >= 32) return fail('Mailbox is full', 429);
        // Make room by forgetting the oldest finished results, never pending commands.
        while (state.jobs.length >= 128) {
          const index = state.jobs.findIndex(job => FINISHED.includes(job.status));
          if (index < 0) return fail('Mailbox is full', 429);
          removed.push(state.jobs[index].id);
          state.jobs.splice(index, 1);
        }
        const job = {id: body.id, method: body.method, params: body.params, instance: body.instance, created: now, expires: now + 30000, status: 'queued'};
        if (new TextEncoder().encode(JSON.stringify(job)).length > 1000000) return fail('Command exceeds 1 MB', 413);
        state.jobs.push(job);
        response = {ok: true, id: body.id, status: 'queued'};
      }
    } else if (action === 'result') {
      const job = state.jobs.find(job => job.id === body.id);
      if (!job) return fail('Unknown request; inspect the scene before retrying an edit', 404);
      response = {ok: true, status: job.status, response: job.response || null};
    } else {
      if (!state.agent || body.instance !== state.agent.instance) return fail('Session changed. Click Start Studio Connection again.', 409);
      if (action === 'stop') {
        state.agent = null;
        for (const job of state.jobs) if (job.status === 'queued') job.status = 'expired';
        loseClaimed(null);
        response = {ok: true};
      } else {
        state.agent.seen = now;
        if (action === 'poll') {
          const job = state.jobs.find(job => job.status === 'queued' && job.instance === body.instance);
          if (job) job.status = 'claimed';
          response = {ok: true, job: job ? {id: job.id, method: job.method, params: job.params, remaining_ms: job.expires - now} : null};
        } else if (action === 'complete') {
          const job = state.jobs.find(job => job.id === body.id && job.instance === body.instance);
          if (!job || !['claimed', 'complete'].includes(job.status)) return fail('Request was not claimed by this session', 409);
          if (!body.response || typeof body.response.ok !== 'boolean') return fail('Invalid result');
          if (job.status !== 'complete') {
            job.response = new TextEncoder().encode(JSON.stringify(body.response)).length > 1000000
              ? {ok: false, error: {type: 'RelayError', message: 'Result exceeds 1 MB. Request less data or a smaller capture.'}}
              : body.response;
            job.status = 'complete';
          }
          response = {ok: true};
        } else return fail('Unknown action', 404);
      }
    }
    for (const id of removed) this.sql.exec('DELETE FROM jobs WHERE id = ?', id);
    for (const job of state.jobs) {
      const data = JSON.stringify(job);
      if (data !== previous.get(job.id)) this.sql.exec('INSERT OR REPLACE INTO jobs (id, data, created) VALUES (?, ?, ?)', job.id, data, job.created);
    }
    this.sql.exec('INSERT OR REPLACE INTO mailbox (id, data) VALUES (1, ?)', JSON.stringify({agent: state.agent}));
    return reply(response);
  }
}
