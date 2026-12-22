/** `n` different random items of a list. */
export function pick<T>(list: T[], n: number): T[] {
  const rest = [...list]
  return Array.from({ length: n }, () => rest.splice(Math.floor(Math.random() * rest.length), 1)[0])
}
