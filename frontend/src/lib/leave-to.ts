/** Navigate to another site. Separate so that tests can stand in for it. */
export function leaveTo(url: string): void {
  window.location.assign(url);
}
