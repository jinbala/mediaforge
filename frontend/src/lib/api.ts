const API_BASE = process.env.NEXT_PUBLIC_API_URL || '/api'

export class ApiError extends Error {
  code: string | null
  constructor(public status: number, message: string, code: string | null = null) {
    super(message)
    this.name = 'ApiError'
    this.code = code
  }
}

// Module-level state shared across all api.* calls.
let csrfToken: string | null = null
let refreshInflight: Promise<boolean> | null = null
let onUnauthorized: (() => void) | null = null

export function setCsrfToken(token: string | null) {
  csrfToken = token
}

export function getCsrfToken(): string | null {
  return csrfToken
}

/**
 * Register a callback invoked when a refresh also fails (session truly dead).
 * The frontend uses this to force-logout the user.
 */
export function setOnUnauthorized(cb: (() => void) | null) {
  onUnauthorized = cb
}

function readCsrfCookie(): string | null {
  if (typeof document === 'undefined') return null
  const name = 'mf_csrf='
  const parts = document.cookie.split(';')
  for (const p of parts) {
    const trimmed = p.trim()
    if (trimmed.indexOf(name) === 0) return decodeURIComponent(trimmed.substring(name.length))
  }
  return null
}

function timeoutSignal(
  signal: AbortSignal | null | undefined,
  ms: number,
): { signal: AbortSignal; clear: () => void } {
  const controller = new AbortController()
  const timer = setTimeout(
    () => controller.abort(new DOMException('Request timeout', 'TimeoutError')),
    ms,
  )

  let onAbort: (() => void) | undefined
  const clear = () => {
    clearTimeout(timer)
    if (signal && onAbort) {
      signal.removeEventListener('abort', onAbort)
    }
  }
  if (signal) {
    if (signal.aborted) {
      controller.abort(signal.reason)
      return { signal: controller.signal, clear }
    }
    onAbort = () => controller.abort(signal.reason)
    signal.addEventListener('abort', onAbort, { once: true })
  }
  return { signal: controller.signal, clear }
}

function isStateChanging(method: string): boolean {
  const m = method.toUpperCase()
  return m !== 'GET' && m !== 'HEAD' && m !== 'OPTIONS'
}

function buildHeaders(
  method: string,
  callerHeaders: HeadersInit | undefined,
  body: BodyInit | null | undefined,
): Headers {
  const headers = new Headers()
  const incoming = new Headers(callerHeaders || {})
  incoming.forEach((value, key) => {
    const lower = key.toLowerCase()
    if (lower !== 'content-type' && lower !== 'x-csrf-token') {
      headers.set(key, value)
    }
  })

  const isFormData = body instanceof FormData
  if (body && !isFormData) headers.set('Content-Type', 'application/json')

  if (isStateChanging(method)) {
    const token = readCsrfCookie() ?? csrfToken
    if (token) headers.set('X-CSRF-Token', token)
  }
  return headers
}

async function parseError(res: Response): Promise<ApiError> {
  const text = await res.text()
  let message = `HTTP ${res.status}`
  let code: string | null = null
  try {
    const data = JSON.parse(text)
    if (data.detail) {
      if (typeof data.detail === 'string') {
        message = data.detail
      } else if (typeof data.detail === 'object') {
        message = data.detail.msg || JSON.stringify(data.detail)
        code = data.detail.code || null
      }
    } else if (data.message) {
      message = data.message
    }
  } catch {
    message = text || message
  }
  return new ApiError(res.status, message, code)
}

/**
 * Attempt a single silent refresh. Concurrent 401s share the same promise.
 * Returns true if refresh succeeded, false otherwise.
 */
async function attemptRefresh(): Promise<boolean> {
  if (refreshInflight) return refreshInflight
  refreshInflight = (async () => {
    try {
      const res = await fetch(`${API_BASE}/v1/auth/refresh`, {
        method: 'POST',
        credentials: 'include',
        headers: buildHeaders('POST', undefined, null),
      })
      if (!res.ok) return false
      const body = await res.json()
      if (body.csrf_token) setCsrfToken(body.csrf_token)
      return true
    } catch {
      return false
    } finally {
      refreshInflight = null
    }
  })()
  return refreshInflight
}

// 通常等待 30 秒。像店铺调研这种较慢的请求可单独设置超时时间。
type ApiRequestOptions = RequestInit & { timeoutMs?: number }

async function request<T>(
  path: string,
  options: ApiRequestOptions,
  read: (response: Response) => Promise<T>,
  retried = false,
): Promise<T> {
  const url = `${API_BASE}${path}`
  const method = options.method || 'GET'
  const headers = buildHeaders(method, options.headers, options.body)
  const { timeoutMs = 30000, ...fetchOptions } = options
  const { signal, clear } = timeoutSignal(options.signal, timeoutMs)
  try {
    const res = await fetch(url, {
      ...fetchOptions,
      method,
      signal,
      headers,
      credentials: 'include',
    })

    if (res.status === 401 && !retried) {
      const err = await parseError(res)
      if (err.code === 'token_expired' || err.code === 'missing_credentials') {
        const refreshed = await attemptRefresh()
        if (refreshed) {
          return request(path, options, read, true)
        }
      }
      onUnauthorized?.()
      throw err
    }

    if (!res.ok) {
      throw await parseError(res)
    }

    return await read(res)
  } finally {
    clear()
  }
}

function requestJson<T>(path: string, options: ApiRequestOptions = {}): Promise<T> {
  return request<T>(path, options, async (response) => {
    if (response.status === 204) return undefined as T
    const contentType = response.headers.get('content-type') || ''
    return contentType.includes('application/json')
      ? response.json() as Promise<T>
      : response.text() as Promise<T>
  })
}

async function requestFormData<T>(
  path: string,
  formData: FormData,
  timeoutMs: number,
  retried = false,
): Promise<T> {
  const url = `${API_BASE}${path}`
  const headers = buildHeaders('POST', undefined, formData)
  const { signal, clear } = timeoutSignal(undefined, timeoutMs)
  try {
    const res = await fetch(url, {
      method: 'POST',
      signal,
      headers,
      body: formData,
      credentials: 'include',
    })

    if (res.status === 401 && !retried) {
      const err = await parseError(res)
      if (err.code === 'token_expired' || err.code === 'missing_credentials') {
        const refreshed = await attemptRefresh()
        if (refreshed) return requestFormData<T>(path, formData, timeoutMs, true)
      }
      onUnauthorized?.()
      throw err
    }

    if (!res.ok) {
      throw await parseError(res)
    }
    return (await res.json()) as T
  } finally {
    clear()
  }
}

export type ProductImportBatch = { id: string; created_at: string }
export type ProductImportBatchDetail = ProductImportBatch & {
  has_next: boolean
  rows: {
    sku: string
    row_number: number
    status: string
    issue: string | null
    saved_images: number
    updated_at: string
  }[]
}

export type ProductImportPreview = {
  rows: {
    row_number: number
    product_id: string
    image_ref: string
    has_image_url: boolean
    image_name: string
    existing: boolean
    overwrite?: {
      fields: { field: string; previous: string | null; replacement: string | null }[]
      existing_cover: boolean
      existing_gallery_count: number
    } | null
  }[]
  skipped: number
  issues: { row_number: number; product_id: string; reason: string }[]
  total: number
  upload_limit: number
}

export type ProductLinkPreview = {
  product_id: string
  title: string
  image_data: string
  gallery_image_data?: string[]
}

export const api = {
  get: <T>(path: string, options?: Pick<ApiRequestOptions, 'signal' | 'cache'>) => requestJson<T>(path, { ...options, method: 'GET' }),
  getFile: (path: string, signal?: AbortSignal) =>
    request(path, { method: 'GET', signal }, (response) => response.blob()),
  download: (path: string, body: unknown) =>
    request(path, { method: 'POST', body: JSON.stringify(body), timeoutMs: 120000 }, async (response) => ({
      blob: await response.blob(),
      fileName: /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') ?? '')?.[1],
    })),
  post: <T>(path: string, body: unknown, options?: Pick<ApiRequestOptions, 'timeoutMs' | 'headers'>) =>
    requestJson<T>(path, { method: 'POST', body: JSON.stringify(body), ...options }),
  put: <T>(path: string, body: unknown) =>
    requestJson<T>(path, { method: 'PUT', body: JSON.stringify(body) }),
  patch: <T>(path: string, body: unknown) =>
    requestJson<T>(path, { method: 'PATCH', body: JSON.stringify(body) }),
  delete: <T>(path: string, body?: unknown) =>
    requestJson<T>(path, { method: 'DELETE', body: body === undefined ? undefined : JSON.stringify(body) }),
  upload: (file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    return requestFormData<{ url: string }>('/v1/upload', formData, 120000)
  },
  uploadGalleryImage: (file: File, folderName: string) => {
    const formData = new FormData()
    formData.append('file', file)
    formData.append('folder_name', folderName)
    return requestFormData<{ id: string; kind: 'uploaded'; original_name: string; file_url: string; folder_id: string; created_at: string }>(
      '/v1/gallery/uploads', formData, 120000,
    )
  },
  addProductPhoto: (documentId: string, url: string) =>
    requestJson<{ gallery_image_urls: string[] }>('/v1/products/photos', {
      method: 'PUT', body: JSON.stringify({ document_id: documentId, url }),
    }),
  importSingleProduct: (formData: FormData) =>
    requestFormData<{ accepted: number; batch_id: string }>('/v1/rag/ingest/image', formData, 120000),
  previewProductImport: (catalog: File, signal: AbortSignal) => {
    const formData = new FormData()
    formData.append('file', catalog)
    return requestJson<ProductImportPreview>('/v1/rag/ingest/preview', {
      method: 'POST', body: formData, signal,
    })
  },
  previewProductLink: (text: string, signal: AbortSignal) =>
    requestJson<ProductLinkPreview>('/v1/rag/ingest/link/preview', {
      method: 'POST', body: JSON.stringify({ text }), signal,
    }),
  previewAmazonImport: (url: string, signal: AbortSignal) =>
    requestJson<{
      title: string; url: string; notice: string | null
      products: { asin: string; title: string; url: string; rank: number | null; image_url: string | null }[]
    }>('/v1/rag/ingest/amazon/preview', { method: 'POST', body: JSON.stringify({ url }), signal, timeoutMs: 55000 }),
  previewAmazonImportGallery: (url: string, signal: AbortSignal) =>
    requestJson<{ asin: string; images: string[] }>('/v1/rag/ingest/amazon/gallery', {
      method: 'POST', body: JSON.stringify({ url }), signal,
    }),
  ingestAmazonProducts: (products: { asin: string; title: string; images: string[] }[]) =>
    requestJson<{ accepted: number; batch_id: string }>('/v1/rag/ingest/amazon', {
      method: 'POST', body: JSON.stringify({ products }),
    }),
  ingestProducts: (catalog: File, images: Map<File, string>, assignments: Record<string, string | string[]>, options?: { onlyValid: boolean; includedSkus: string[] }) => {
    const formData = new FormData()
    formData.append('file', catalog)
    formData.append('track_import', 'true')
    for (const [image, name] of images) formData.append('images', image, name)
    formData.append('image_assignments', JSON.stringify(assignments))
    if (options) {
      formData.append('only_valid', String(options.onlyValid))
      formData.append('included_skus', JSON.stringify(options.includedSkus))
    }
    return requestFormData<{ accepted: number; message: string; batch_id?: string }>(
      '/v1/rag/ingest',
      formData,
      120000,
    )
  },
  productImportBatches: (offset = 0) =>
    requestJson<ProductImportBatch[]>(`/v1/rag/imports?offset=${offset}`),
  productImportBatch: (id: string, offset = 0) =>
    requestJson<ProductImportBatchDetail>(`/v1/rag/imports/${encodeURIComponent(id)}?offset=${offset}`),
  retryProductImportRow: (id: string, sku: string) =>
    requestJson<{ status: string }>(`/v1/rag/imports/${encodeURIComponent(id)}/retry`, {
      method: 'POST', body: JSON.stringify({ sku }),
    }),
  ragStatus: () =>
    requestJson<{ status: string; count: number; backend: string }>('/v1/rag/status'),
  streamSse: (
    path: string,
    onMessage: (data: string) => void,
    onDone?: () => void,
    onError?: (err: Error) => void,
    options: {
      method?: string
      body?: BodyInit
      query?: Record<string, string>
      signal?: AbortSignal
    } = {},
  ): (() => void) => {
    const method = options.method || 'GET'
    const query = options.query ? '?' + new URLSearchParams(options.query).toString() : ''
    const url = `${API_BASE}${path}${query}`
    const abort = new AbortController()
    if (options.signal) {
      if (options.signal.aborted) {
        abort.abort(options.signal.reason)
      } else {
        options.signal.addEventListener('abort', () => abort.abort(options.signal?.reason), {
          once: true,
        })
      }
    }

    const openStream = async (retried = false): Promise<void> => {
      const headers: Record<string, string> = { Accept: 'text/event-stream' }
      const contentType =
        options.body && !(options.body instanceof FormData) ? 'application/json' : undefined
      if (contentType) headers['Content-Type'] = contentType
      if (isStateChanging(method)) {
        const token = readCsrfCookie() ?? csrfToken
        if (token) headers['X-CSRF-Token'] = token
      }

      const res = await fetch(url, {
        method,
        body: options.body,
        signal: abort.signal,
        headers,
        credentials: 'include',
      })
      if (res.status === 401 && !retried) {
        const refreshed = await attemptRefresh()
        if (refreshed) return openStream(true)
        onUnauthorized?.()
      }
      if (!res.ok || !res.body) throw new Error(`SSE failed: ${res.status}`)
        const reader = res.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''

        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const lines = buffer.split('\n\n')
          buffer = lines.pop() || ''
          for (const chunk of lines) {
            const dataLines = chunk.split('\n').filter((l) => l.startsWith('data:'))
            if (dataLines.length) {
              onMessage(dataLines.map((l) => l.slice(5).trim()).join('\n'))
            }
          }
        }
        onDone?.()
    }

    openStream().catch((err) => {
        if (err instanceof DOMException && err.name === 'AbortError') return
        onError?.(err)
      })

    return () => abort.abort()
  },
}
