// Deployed entry point: only the handler and the Durable Object class leave the bundle.
// worker.js also exports constants for the tests, which local workerd (Miniflare) refuses as entry points.
export { default, TeamDO } from "./worker.js";
