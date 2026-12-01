import { resolveProjectDir, loadConfig, loadTokenCache } from '../config/store.js';
import { buildCookie } from '../platform/auth.js';
import { getDraftVersion, getPageSchema, getBizflows } from '../platform/api.js';
import { buildPageComponents } from '../snapshot/components.js';
const identifier = /^[A-Za-z0-9_/-]{1,128}$/;
const outputBytes = 64 * 1024;
export async function readPageEvidence(opts, api = { getDraftVersion, getPageSchema, getBizflows }) {
    const dir = resolveProjectDir(opts);
    const config = loadConfig(dir);
    if (!identifier.test(opts.route) || opts.route.includes('//') || !opts.route.replace(/^\//, '')) {
        return { ok: false, error_code: 'LIVE_PAGE_ROUTE_INVALID' };
    }
    if (!config || config.url !== opts.url || config.appId !== opts.appId || config.siteOutId !== opts.siteOutId
        || config.apiPrefix !== opts.apiPrefix || (config.loginUrl || '') !== (opts.loginUrl || '')) {
        return { ok: false, error_code: 'LIVE_PAGE_SCOPE_MISMATCH' };
    }
    const cached = loadTokenCache(dir);
    if (typeof cached?.token !== 'string' || !cached.token) {
        return { ok: false, error_code: 'LIVE_PAGE_SESSION_REQUIRED' };
    }
    const ctx = { baseUrl: config.url, appId: config.appId, siteOutId: config.siteOutId,
        cookie: buildCookie(cached.token, config.companyId, config.orgIdentityId),
        getRetries: 0, noSchemaRetry: true, strictBizflows: true, getTimeoutMs: 2500, getMaxBytes: 2 * 1024 * 1024 };
    try {
        const dataVersionId = await api.getDraftVersion(ctx, config.apiPrefix, config.appId, config.siteOutId);
        const schema = await api.getPageSchema(ctx, config.apiPrefix, {
            route: opts.route, appId: config.appId, siteOutId: config.siteOutId, dataVersionId,
        });
        const root = schema?.content?.schema ?? schema;
        if (!root || typeof root !== 'object' || Array.isArray(root) || !root.properties || typeof root.properties !== 'object') {
            return { ok: false, error_code: 'LIVE_PAGE_SCHEMA_UNAVAILABLE' };
        }
        const flows = opts.actions ? await api.getBizflows(ctx, config.apiPrefix, config.appId, opts.route) : [];
        if (!Array.isArray(flows)) {
            return { ok: false, error_code: 'LIVE_PAGE_ACTIONS_UNAVAILABLE' };
        }
        const limit = Number(opts.limit);
        const summary = buildPageComponents(schema);
        const result = { ok: true, route: opts.route, dataVersionId, appId: config.appId, siteOutId: config.siteOutId,
            mainModel: summary.modelInfo?.ModelKey ?? null,
            components: summary.componentList.slice(0, limit).map(row => ({
                id: row.id, type: row.componentType, title: row.title,
            })),
            actions: flows.slice(0, limit).map(row => ({ refId: row.id, code: row.code, name: row.name, enabled: row.state !== false })),
            component_count: summary.componentList.length, action_count: flows.length,
        };
        return Buffer.byteLength(JSON.stringify(result), 'utf8') <= outputBytes ? result
            : { ok: false, error_code: 'LIVE_PAGE_OUTPUT_LIMIT' };
    }
    catch (error) {
        const code = ['DRAFT_VERSION_UNAVAILABLE', 'DRAFT_BINDING_MISMATCH', 'LIVE_PAGE_ACTIONS_UNAVAILABLE'].includes(error?.code) ? error.code
            : [401, 403].includes(error?.status) ? 'LIVE_PAGE_SESSION_EXPIRED' : 'LIVE_PAGE_READ_FAILED';
        return { ok: false, error_code: code };
    }
}
//# sourceMappingURL=page-evidence.js.map