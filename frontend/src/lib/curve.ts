export type Point = [number, number]

/** The evidence thread: a smooth path with a horizontal tangent at each point, so it never overshoots their y range. */
export const threadPath = (pts: Point[]) =>
  pts.reduce((d, [x, y], i) => {
    if (!i) return `M ${x} ${y}`
    const [px, py] = pts[i - 1]
    const mid = (px + x) / 2
    return `${d} C ${mid} ${py} ${mid} ${y} ${x} ${y}`
  }, '')
