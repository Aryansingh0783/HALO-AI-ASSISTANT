let system
let current = { theme: 'system' }

export function resolveTheme({ theme } = {}, systemDark = false) {
  if (theme === 'light' || theme === 'dark') return theme
  return systemDark ? 'dark' : 'light'
}

function paint() {
  const root = document.documentElement
  const mode = resolveTheme(current, system.matches)
  if (root.dataset.theme === mode) return
  // Change text and backgrounds together, even on controls with hover transitions.
  root.classList.add('changing-theme')
  root.dataset.theme = mode
  void root.offsetWidth
  root.classList.remove('changing-theme')
}

export function applyTheme(appearance) {
  if (!appearance?.theme) return
  current = appearance
  paint()
}

export function startTheme() {
  system = matchMedia('(prefers-color-scheme: dark)')
  paint()
  system.addEventListener('change', paint)
}
