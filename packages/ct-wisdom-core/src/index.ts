/**
 * ct-wisdom-core — shared TypeScript core for Curated Thoughts Intuitive
 * Wisdom live delivery. Implements spec Annex A normatively; host adapters
 * (deepseek, opencode, openclaw) stay thin.
 */

export * from './constants.js';
export * from './ledger.js';
export * from './breaker.js';
export * from './targets_fail.js';
export * from './render.js';
export * from './match.js';
export * from './engine.js';
export * from './types.js';
export * from './verbose.js';
export * from './activity.js';
export * from './text.js';
export * from './lru.js';
export * from './budget.js';
export * from './spawn.js';
export * from './brief.js';
export { BRAIN_PATH_VARS, rootCwdOk } from './root_cwd.js';
