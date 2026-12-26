// Display choices are applied before the page is drawn, so a dark page never
// flashes white. The controls sit in the More menu.
;(() => {
  const root = document.documentElement
  const sizes = [14, 15, 16, 17, 18, 20, 22]
  let size = sizes.includes(Number(localStorage.textSize))
    ? Number(localStorage.textSize)
    : 16

  function apply() {
    root.style.setProperty('--reading-size', size + 'px')
    root.dataset.font = localStorage.readFont === 'sans' ? 'sans' : 'serif'
    root.dataset.width = ['wide', 'book'].includes(localStorage.pageWidth)
      ? localStorage.pageWidth
      : 'full'
    root.dataset.theme = localStorage.theme === 'dark' ? 'dark' : 'light'
  }
  apply()

  document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id)
    function show() {
      $('text-size').value = size
      $('text-smaller').disabled = size === sizes[0]
      $('text-larger').disabled = size === sizes.at(-1)
    }
    function step(by) {
      size = sizes[sizes.indexOf(size) + by] ?? size
      localStorage.textSize = size
      apply()
      show()
    }
    $('text-smaller').onclick = () => step(-1)
    $('text-larger').onclick = () => step(1)
    $('read-font').value = root.dataset.font
    $('read-font').onchange = () => {
      localStorage.readFont = $('read-font').value
      apply()
    }
    $('page-width').value = root.dataset.width
    $('page-width').onchange = () => {
      localStorage.pageWidth = $('page-width').value
      apply()
    }
    $('dark-mode').checked = root.dataset.theme === 'dark'
    $('dark-mode').onchange = () => {
      localStorage.theme = $('dark-mode').checked ? 'dark' : 'light'
      apply()
    }
    show()
  })
})()
