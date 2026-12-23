// Windows needs no system permission for desktop control. Only screen reading
// and the microphone are choices of the user.
export function accessPrompt(state, issue = '', setup = false) {
  const p = state.permissions || {}
  const desktop =
    setup || /screen access|screen context|screen reading|active window|desktop (access|control|setup)/i.test(issue)
  if (desktop && !state.prefs.screen)
    return {
      enable: true,
      steps: [],
      label: 'Screen off',
      hint: 'Share the active window’s title, labels and text with your model. Images stay off.',
    }
  if (/microphone|audio input/i.test(issue) && !p.microphone)
    return {
      steps: [['microphone', 'Microphone']],
      label: 'Check Microphone',
      hint: 'Allow access in Windows settings. Jarvis will check again automatically.',
    }
  return { steps: [], label: '', hint: 'Desktop control is ready.' }
}

// Match only known stop reasons. Never render an instruction, URL or
// action supplied by a page or provider as part of Jarvis's own help.
export function desktopHint(message) {
  switch (message) {
    case 'Approval timed out':
    case 'Approval expired. Repeat the task.':
      return 'Ask again and answer the new card within 45 seconds.'
    default:
      return ''
  }
}
