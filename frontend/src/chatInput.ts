export function sendOnCommandEnter(event: Event, send: () => void) {
  if (!(event instanceof KeyboardEvent) || event.isComposing || (!event.ctrlKey && !event.metaKey)) return
  event.preventDefault()
  send()
}
