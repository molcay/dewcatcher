// Space the login window needs around the remote screen: margins, header, toolbar, footer.
const HORIZONTAL_CHROME = 24
const VERTICAL_CHROME = 200

const clamp = (value: number, min: number, max: number): number =>
  Math.round(Math.min(max, Math.max(min, value)))

/** A remote screen that fits the login window, so pages show at their normal size. */
export function loginScreenSize(): { width: number; height: number } {
  return {
    width: clamp(window.innerWidth - HORIZONTAL_CHROME, 800, 1920),
    height: clamp(window.innerHeight - VERTICAL_CHROME, 500, 1200),
  }
}
