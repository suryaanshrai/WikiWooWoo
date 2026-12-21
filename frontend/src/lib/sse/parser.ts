export interface SseMessage {
  id?: string
  event: string
  data: string
}

/** Incremental text/event-stream parser. Feed decoded text chunks; handles CRLF/LF/CR splits across chunks. */
export class SseParser {
  private buf = ''
  private id: string | undefined
  private event = ''
  private data: string[] = []
  retry: number | undefined
  lastEventId = ''
  /** True if the last feed() carried only comments/keepalives or any bytes at all. */
  constructor(private onMessage: (m: SseMessage) => void) {}

  feed(chunk: string) {
    this.buf += chunk
    // Normalise line endings; keep a trailing lone CR since an LF may follow in the next chunk.
    let tail = ''
    if (this.buf.endsWith('\r')) {
      tail = '\r'
      this.buf = this.buf.slice(0, -1)
    }
    const lines = this.buf.replace(/\r\n|\r/g, '\n').split('\n')
    this.buf = (lines.pop() ?? '') + tail
    for (const line of lines) this.line(line)
  }

  private line(line: string) {
    if (line === '') {
      if (this.data.length) {
        if (this.id !== undefined) this.lastEventId = this.id
        this.onMessage({ id: this.id ?? undefined, event: this.event || 'message', data: this.data.join('\n') })
      }
      this.event = ''
      this.data = []
      this.id = undefined
      return
    }
    if (line.startsWith(':')) return
    const i = line.indexOf(':')
    const field = i === -1 ? line : line.slice(0, i)
    let value = i === -1 ? '' : line.slice(i + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'data') this.data.push(value)
    else if (field === 'event') this.event = value
    else if (field === 'id') this.id = value
    else if (field === 'retry' && /^\d+$/.test(value)) this.retry = Number(value)
  }
}
