// Sidebar nav scroll position across navigation (#526).
//
// The nav keeps whatever scroll position the user left it at. The
// only correction allowed is when the active entry is fully
// off-screen (a direct landing on a low entry in a short window):
// then scroll the minimum amount that brings it fully into view,
// with 8px to spare so the row and its active bar are never
// flush-clipped at an edge. A partially visible active entry is
// NOT fine (#549): Jan 1 deep UI found the active row half-covered
// at the fold on both sites. Nudge the minimum amount to reveal it
// fully; fully visible rows never move, so no between-pages jump.
export function nextNavScrollTop(
  currentScrollTop: number,
  nav: { top: number; bottom: number },
  item: { top: number; bottom: number },
): number {
  if (nav.bottom <= nav.top) {
    // No layout yet (hidden or not measured): never move.
    return currentScrollTop
  }
  if (item.top < nav.top + 8) {
    // Above or clipped at the top edge: scroll up just enough.
    return Math.max(0, currentScrollTop - (nav.top + 8 - item.top))
  }
  if (item.bottom > nav.bottom - 8) {
    // Below or clipped at the bottom edge: scroll down just enough.
    return currentScrollTop + (item.bottom - (nav.bottom - 8))
  }
  // Fully visible with spare: preserve the position exactly.
  return currentScrollTop
}
