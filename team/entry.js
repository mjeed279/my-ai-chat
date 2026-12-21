// Deployed entry point. The Workers runtime rejects named exports that are not handlers or classes,
// and worker.js exports constants for the tests, so only these two leave the bundle.
export { default, TeamDO } from "./worker.js";
