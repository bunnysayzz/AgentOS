// Sidebar nav scroll position across navigation (#526).
//
// The nav keeps whatever scroll position the user left it at. The
// only correction allowed is when the active entry is fully
// off-screen (a direct landing on a low entry in a short window):
// then scroll the minimum amount that brings it fully into view,
// with 8px to spare so the row and its active bar are never
// flush-clipped at an edge. A partially visible active entry is
// on-screen: moving for it is what made the sidebar jump between
// pages, inconsistently, depending on where the clicked row sat.
export function nextNavScrollTop(
  currentScrollTop: number,
  nav: { top: number; bottom: number },
  item: { top: number; bottom: number },
): number {
  if (nav.bottom <= nav.top) {
    // No layout yet (hidden or not measured): never move.
    return currentScrollTop
  }
  if (item.bottom <= nav.top) {
    // Fully above the viewport: scroll up just enough.
    return Math.max(0, currentScrollTop - (nav.top + 8 - item.top))
  }
  if (item.top >= nav.bottom) {
    // Fully below the viewport: scroll down just enough.
    return currentScrollTop + (item.bottom - (nav.bottom - 8))
  }
  // Any part visible: preserve the position exactly.
  return currentScrollTop
}
