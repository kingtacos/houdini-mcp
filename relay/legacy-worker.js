// Compatibility endpoint for workstations installed before the service rename.
export {SessionMailbox} from './worker.js';
export default {
  fetch(request, env) {
    return env.SERVICE.fetch(request);
  }
};
