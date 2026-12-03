import { createServer, type Server } from 'node:http';
import { afterEach, describe, expect, it } from 'vitest';
import { login } from '../src/platform/auth.js';
import { platformGet, platformPost } from '../src/platform/http-client.js';

const servers: Server[] = [];
afterEach(async () => {
    await Promise.all(servers.splice(0).map(server => new Promise<void>((resolve, reject) => {
        server.close(error => error ? reject(error) : resolve());
        server.closeAllConnections();
    })));
});

async function platform(options: { status?: number; applicationStatus?: number } = {}) {
    const requests: { method: string; headers: Record<string, unknown> }[] = [];
    const server = createServer((req, res) => {
        requests.push({ method: req.method || '', headers: req.headers });
        const origin = `http://${req.headers.host}`;
        const accepted = req.headers['user-agent'] === 'GXP-Lowcode-Client/1.0'
            && req.headers.referer === `${origin}/` && req.headers.origin === origin;
        res.statusCode = accepted ? options.status ?? 200 : 403;
        res.setHeader('content-type', 'application/json');
        if (accepted && req.url === '/gxp2/api/auth/login')
            res.setHeader('set-cookie', 'token=synthetic-token; HttpOnly');
        res.end(JSON.stringify({ statusCode: options.applicationStatus ?? res.statusCode, data: [] }));
    });
    servers.push(server);
    await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
    const address = server.address();
    if (!address || typeof address === 'string')
        throw new Error('Expected local test server');
    return { origin: `http://127.0.0.1:${address.port}`, requests };
}

describe('platform request context', () => {
    it('supplies the current platform origin and client identity on GET and POST without losing auth context', async () => {
        const fixture = await platform();
        const ctx = { baseUrl: fixture.origin, cookie: 'token=synthetic-session', appId: 'app', siteOutId: 'site' };
        await expect(platformGet(ctx, '/gxp2', '/api/app_info')).resolves.toMatchObject({ statusCode: 200 });
        await expect(platformPost(ctx, '/gxp2', '/api/fixture', {}, 'application/json')).resolves.toMatchObject({ statusCode: 200 });
        expect(fixture.requests.map(request => request.method)).toEqual(['GET', 'POST']);
        for (const request of fixture.requests) {
            expect(request.headers.cookie).toBe(ctx.cookie);
            expect(request.headers.appid).toBe(ctx.appId);
            expect(request.headers.siteoutid).toBe(ctx.siteOutId);
        }
    });

    it('derives the request context anew when the platform changes', async () => {
        const first = await platform();
        const second = await platform();
        const ctx = { baseUrl: first.origin, cookie: 'token=synthetic-session' };
        await platformGet(ctx, '/gxp2', '/api/app_info');
        ctx.baseUrl = second.origin;
        await platformGet(ctx, '/gxp2', '/api/app_info');
        expect(first.requests[0].headers.referer).toBe(`${first.origin}/`);
        expect(second.requests[0].headers.referer).toBe(`${second.origin}/`);
        expect(second.requests[0].headers.origin).toBe(second.origin);
    });

    it('sends the same client and origin context during native login', async () => {
        const fixture = await platform();
        await expect(login(`${fixture.origin}/gxp2`, { account: 'synthetic-account', password: 'synthetic-password' }))
            .resolves.toEqual({ token: 'synthetic-token' });
        expect(fixture.requests).toHaveLength(1);
        expect(fixture.requests[0].method).toBe('POST');
        expect(fixture.requests[0].headers['content-type']).toBe('application/x-www-form-urlencoded; charset=UTF-8');
        expect(fixture.requests[0].headers['x-requested-with']).toBe('XMLHttpRequest');
    });

    it.each([
        { status: 403, applicationStatus: 403 },
        { status: 200, applicationStatus: 403 },
        { status: 200, applicationStatus: 401 },
    ])('preserves POST HTTP $status / application $applicationStatus without retrying', async options => {
        const fixture = await platform(options);
        const ctx = { baseUrl: fixture.origin, cookie: 'token=synthetic-session' };
        await expect(platformPost(ctx, '/gxp2', '/api/fixture', {}, 'application/json'))
            .rejects.toMatchObject({ status: options.applicationStatus });
        expect(fixture.requests).toHaveLength(1);
    });
});
