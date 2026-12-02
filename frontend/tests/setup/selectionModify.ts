/* happy-dom has no Selection.modify, which every browser has. prosemirror-view
 * (1.44) calls it when a click puts the cursor at a line boundary, to set the
 * cursor's side; without it a click in the editor throws. A no-op leaves the
 * selection where prosemirror put it, so prosemirror writes the selection
 * itself, its own fallback when modify lands elsewhere. */
const selection = Selection.prototype as Partial<Selection>;
if (typeof selection.modify !== 'function') {
  Object.defineProperty(Selection.prototype, 'modify', { value: () => undefined, configurable: true });
}
