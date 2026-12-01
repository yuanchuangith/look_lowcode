import { mkdtempSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { saveConfig, saveTokenCache } from '../src/config/store.js';
import { readPageEvidence } from '../src/commands/page-evidence.js';

let dir;
const options = { route: '/job-task', url: 'https://fixture.invalid', apiPrefix: '/gxp2', appId: 'app',
    siteOutId: 'site', limit: '3', actions: true };

beforeEach(() => {
    dir = mkdtempSync(join(tmpdir(), 'cpm-page-'));
    saveConfig(dir, { url: options.url, appId: options.appId, siteOutId: options.siteOutId, apiPrefix: options.apiPrefix });
});

afterEach(() => rmSync(dir, { recursive: true, force: true }));

describe('bounded exact draft page evidence', () => {
    const api = () => ({
        getDraftVersion: vi.fn().mockResolvedValue('draft-version'),
        getPageSchema: vi.fn().mockResolvedValue({ content: { schema: { properties: {
            child: { name: 'Child', 'x-component': 'FormTable', 'x-component-props': { title: 'Grid' } },
        } } } }),
        getBizflows: vi.fn().mockResolvedValue([{ id: 'ref1', code: 'ACT1', name: 'Action' }]),
    });

    it('reads only the selected draft page and compact action directory without returning authentication', async () => {
        saveTokenCache(dir, { token: 'synthetic-test-token' });
        const transport = api();
        const result = await readPageEvidence({ ...options, cwd: dir }, transport);
        expect(result).toMatchObject({ ok: true, route: '/job-task', dataVersionId: 'draft-version', appId: 'app',
            siteOutId: 'site', action_count: 1, actions: [{ refId: 'ref1', code: 'ACT1' }] });
        expect(JSON.stringify(result)).not.toContain('synthetic-test-token');
        expect(transport.getDraftVersion).toHaveBeenCalledOnce();
        expect(transport.getPageSchema).toHaveBeenCalledOnce();
        expect(transport.getBizflows).toHaveBeenCalledOnce();
        expect(transport.getPageSchema).toHaveBeenCalledWith(
            expect.objectContaining({ getRetries: 0, noSchemaRetry: true }), '/gxp2',
            expect.objectContaining({ route: '/job-task', dataVersionId: 'draft-version' }));
    });

    it('requires a compatible local binding and a token before API reads', async () => {
        const transport = api();
        await expect(readPageEvidence({ ...options, cwd: dir }, transport)).resolves.toMatchObject({ error_code: 'LIVE_PAGE_SESSION_REQUIRED' });
        saveTokenCache(dir, { token: 'synthetic-test-token' });
        await expect(readPageEvidence({ ...options, appId: 'other', cwd: dir }, transport)).resolves.toMatchObject({ error_code: 'LIVE_PAGE_SCOPE_MISMATCH' });
        expect(transport.getDraftVersion).not.toHaveBeenCalled();
    });

    it('reports an expired session without attempting login or more page reads', async () => {
        saveTokenCache(dir, { token: 'synthetic-test-token' });
        const transport = api();
        transport.getDraftVersion.mockRejectedValue({ status: 401 });
        await expect(readPageEvidence({ ...options, cwd: dir }, transport)).resolves.toMatchObject({ error_code: 'LIVE_PAGE_SESSION_EXPIRED' });
        expect(transport.getPageSchema).not.toHaveBeenCalled();
        expect(transport.getBizflows).not.toHaveBeenCalled();
    });
});
