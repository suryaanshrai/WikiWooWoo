import { patch } from '../../lib/api/client'
import { useAuth } from '../../lib/auth/authStore'
import type { Mode } from '../../lib/types'

/** The mode the user picked last. It stays until they pick another one. */
export const useMode = (): Mode => useAuth((s) => s.user?.settings.default_mode ?? 'fast')

/** Show the choice at once, then save it for the next visit and other devices. */
export async function chooseMode(mode: Mode) {
  useAuth.setState(({ user }) => ({ user: user && { ...user, settings: { ...user.settings, default_mode: mode } } }))
  await patch('/v1/me', { settings: { default_mode: mode } })
}
