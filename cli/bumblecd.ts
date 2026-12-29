/** Server-side automation client. Keep tokens outside browser bundles. */
export interface Deployment {
  id: number;
  operation: string;
  state: 'queued' | 'running' | 'converging' | 'preview' | 'submitted' | 'failed';
  state_label: string;
  image: string;
  error: string;
  rollback_target: number | null;
  created_at: string;
  updated_at: string;
}

export interface Service {
  id: number;
  slug: string;
  project: string;
  environment: string;
  image: string;
  repository: string;
  revision: string;
  port: number;
  replicas: number;
  domains: string[];
  tags: string[];
  latest_deployment: Deployment | null;
}

function id(value: number) {
  if (!Number.isSafeInteger(value) || value < 1) throw new RangeError('Expected a positive integer ID.');
  return String(value);
}

export class BumbleCD {
  #base: string;
  #token: string;

  constructor(url: string, token: string) {
    const endpoint = new URL(url);
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(endpoint.hostname);
    if (!token || endpoint.username || endpoint.password || endpoint.pathname !== '/' ||
        endpoint.search || endpoint.hash || (endpoint.protocol !== 'https:' && !(local && endpoint.protocol === 'http:'))) {
      throw new Error('Provide a dashboard origin using HTTPS or loopback HTTP, and a token.');
    }
    this.#base = endpoint.origin + '/api/v1/';
    this.#token = token;
  }

  async #request<T>(path: string, body?: object): Promise<T> {
    const response = await fetch(this.#base + path, {
      method: body ? 'POST' : 'GET', redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(20000),
      headers: { Authorization: 'Bearer ' + this.#token, 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) throw new Error('BumbleCD request failed with HTTP ' + response.status);
    return response.json() as Promise<T>;
  }

  async *services(filters: { project?: string; environment?: string } = {}): AsyncGenerator<Service> {
    const params = new URLSearchParams(filters);
    while (true) {
      const page = await this.#request<{ services: Service[]; after?: number }>('services/?' + params);
      yield* page.services;
      if (!page.after) return;
      if (page.after <= Number(params.get('after'))) throw new Error('Invalid pagination cursor.');
      params.set('after', id(page.after));
    }
  }

  service(key: number) {
    return this.#request<{ service: Service; deployments: Deployment[] }>('services/' + id(key) + '/');
  }

  clusterStatus() {
    return this.#request<{ nodes: number; ready: number; managers: number; services: number; converged: number }>('cluster');
  }

  applyPlan(key: number) {
    return this.#request<{ id: number; applied_at: string; deployments: number[] }>('stack-plans/' + id(key) + '/apply', {});
  }

  deployment(key: number) {
    return this.#request<{ deployment: Deployment; service: Pick<Service, 'id' | 'slug' | 'project' | 'environment'> }>(
      'deployments/' + id(key) + '/',
    );
  }

  deploy(key: number) {
    return this.#request<{ deployment: Deployment }>('services/' + id(key) + '/deploy', {});
  }

  rollback(key: number, target?: number) {
    const body = target === undefined ? {} : { deployment_id: Number(id(target)) };
    return this.#request<{ deployment: Deployment }>('services/' + id(key) + '/rollback', body);
  }

  scale(key: number, replicas: number) {
    return this.#request<{ message: string }>('services/' + id(key) + '/scale', { replicas });
  }

  signal(key: number, metric: 'redis' | 'rabbitmq' | 'custom' | 'connections', value: number) {
    if (!Number.isFinite(value) || value < 0) throw new RangeError('Expected a nonnegative gauge.');
    return this.#request<{ accepted: boolean }>('services/' + id(key) + '/signal', { metric, value });
  }

  logs(key: number) {
    return this.#request<{ logs: string }>('services/' + id(key) + '/logs');
  }
}
