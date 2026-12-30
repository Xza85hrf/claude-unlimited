// Dark or light. Loaded in <head>, so that it runs before the first paint:
// app.js comes after the page, which would show the other theme until then.
const _systemLight = window.matchMedia('(prefers-color-scheme: light)');

// What was picked in this browser, otherwise what the system is set to.
function currentTheme() {
  return localStorage.getItem('cu-theme') || (_systemLight.matches ? 'light' : 'dark');
}

document.documentElement.classList.toggle('light-theme', currentTheme() === 'light');
