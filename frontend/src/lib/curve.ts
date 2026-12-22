export type Point = [number, number]

/** The evidence thread: a smooth path with a horizontal tangent at each point, so it never overshoots their y range. */
export const threadPath = (pts: Point[]) =>
  pts.reduce((d, [x, y], i) => {
    if (!i) return `M ${x} ${y}`
    const [px, py] = pts[i - 1]
    const mid = (px + x) / 2
    return `${d} C ${mid} ${py} ${mid} ${y} ${x} ${y}`
  }, '')

/** The point at `t` (0 to 1) on the thread between two points. */
export function threadPoint([ax, ay]: Point, [bx, by]: Point, t: number): Point {
  const mid = (ax + bx) / 2
  const near = 3 * t * (1 - t) ** 2
  const far = 3 * t ** 2 * (1 - t)
  return [ax * (1 - t) ** 3 + mid * (near + far) + bx * t ** 3, ay + (by - ay) * (far + t ** 3)]
}
