import { useEffect } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { fetchStream } from '../lib/sse/fetchStream'
import { handleNotification } from '../lib/notifications/coordinator'

/** One /v1/stream per tab while authenticated; signals invalidate query caches and raise notifications. */
export function UserStream() {
  const qc = useQueryClient()
  useEffect(() => {
    const ctl = new AbortController()
    const invalidate = (...keys: string[]) => keys.forEach((k) => void qc.invalidateQueries({ queryKey: [k] }))
    void fetchStream({
      url: '/v1/stream',
      signal: ctl.signal,
      onMessage: (m) => {
        let d: any
        try {
          d = JSON.parse(m.data)
        } catch {
          return
        }
        switch (m.event) {
          case 'hello':
            invalidate('chats', 'chat', 'run', 'map', 'me')
            for (const n of d.pending_notifications ?? [])
              void handleNotification({
                id: n.notification_id,
                title: 'Research finished',
                body: n.question_preview ?? '',
                targetPath: `/chats/${n.chat_id}?run=${n.run_id}`,
              })
            break
          case 'run.status_changed':
          case 'queue.position':
          case 'chat.updated':
            invalidate('chats', 'chat', 'run', 'map', 'me')
            break
          case 'notification.due':
            void handleNotification({ id: d.notification_id, title: d.title, body: d.body, targetPath: d.target_path })
            break
          case 'clarification.reminder':
            void handleNotification({
              id: d.run_id,
              title: 'Clarification needed',
              body: 'Your clarification expires in 30 minutes.',
              targetPath: d.target_path ?? `/chats/${d.chat_id}?run=${d.run_id}`,
              ack: false,
            })
            break
          case 'service.paused':
          case 'service.resumed':
            invalidate('me')
        }
      },
    })
    return () => ctl.abort()
  }, [qc])
  return null
}
