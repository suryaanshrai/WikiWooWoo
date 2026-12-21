export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public retryAfter?: number,
    public details?: unknown,
  ) {
    super(message)
  }
}

export async function toApiError(res: Response): Promise<ApiError> {
  let code = 'http_' + res.status
  let message = res.statusText || 'Request failed'
  let details: unknown
  try {
    const j = await res.json()
    if (j?.error) {
      code = j.error.code ?? code
      message = j.error.message ?? message
      details = j.error.details
    }
  } catch {
    /* non-JSON body */
  }
  const ra = Number(res.headers.get('Retry-After'))
  return new ApiError(res.status, code, message, Number.isFinite(ra) && ra > 0 ? ra : undefined, details)
}
