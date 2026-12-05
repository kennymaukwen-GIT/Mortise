// Phone or computer: some advice depends on it (the "Take a photo" button only exists on touch screens).

/** Same test as the CSS that shows the "Take a photo" button (styles/app.css: @media (hover: none) and (pointer: coarse)). */
export const TOUCH_QUERY = "(hover: none) and (pointer: coarse)";

/** True on a phone or tablet (a touch screen without a mouse). */
export function isTouchDevice(): boolean {
  try {
    return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(TOUCH_QUERY).matches;
  } catch {
    return false;
  }
}
