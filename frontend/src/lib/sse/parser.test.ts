import { describe, expect, it } from 'vitest'
import { SseParser, type SseMessage } from './parser'

function run(chunks: string[]) {
  const out: SseMessage[] = []
  const p = new SseParser((m) => out.push(m))
  chunks.forEach((c) => p.feed(c))
  return { out, p }
}

describe('SseParser', () => {
  it('parses id/event/data frames and ignores keepalive comments', () => {
    const { out, p } = run([': keepalive\n\nretry: 3000\n\nid: 7\nevent: stage.started\ndata: {"a":1}\n\n'])
    expect(out).toEqual([{ id: '7', event: 'stage.started', data: '{"a":1}' }])
    expect(p.retry).toBe(3000)
    expect(p.lastEventId).toBe('7')
  })
  it('handles frames split across chunks, CRLF and a CR/LF boundary', () => {
    const { out } = run(['id: 1\r\nevent: a\r\ndat', 'a: x\r', '\n\r\nid: 2\ndata: y\n', '\n'])
    expect(out.map((m) => [m.id, m.event, m.data])).toEqual([['1', 'a', 'x'], ['2', 'message', 'y']])
  })
  it('joins multi-line data with newline', () => {
    expect(run(['data: a\ndata: b\n\n']).out[0].data).toBe('a\nb')
  })
  it('keeps multibyte text intact when decoded by a streaming TextDecoder', () => {
    const bytes = new TextEncoder().encode('data: héllo€\n\n')
    const dec = new TextDecoder()
    const out: SseMessage[] = []
    const p = new SseParser((m) => out.push(m))
    for (let i = 0; i < bytes.length; i += 3) p.feed(dec.decode(bytes.slice(i, i + 3), { stream: true }))
    expect(out[0].data).toBe('héllo€')
  })
})
