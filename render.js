import MarkdownIt from 'markdown-it'
import { tex } from '@mdit/plugin-tex'
import katex from 'katex'
import hljs from 'highlight.js/lib/common'
import DOMPurify from 'dompurify'

// Keep raw HTML, external image fetches and executable links out of answers.
const md = new MarkdownIt({ html: false, linkify: true }).disable('image')
md.validateLink = (url) => /^https?:\/\//i.test(url)
md.use(tex, {
  delimiters: 'all',
  mathFence: true,
  render(formula, displayMode, env) {
    const id = env.formulas.push({ formula, displayMode }) - 1
    return '<span data-equation="' + id + '"></span>'
  },
})

window.renderStudyAnswer = (text) => {
  const env = { formulas: [] }
  const html = md.render(text, env)
  const fragment = DOMPurify.sanitize(html, {
    RETURN_DOM_FRAGMENT: true,
    ALLOWED_TAGS: [
      'p',
      'blockquote',
      'a',
      'em',
      'strong',
      's',
      'ul',
      'ol',
      'li',
      'hr',
      'br',
      'code',
      'pre',
      'span',
      'h1',
      'h2',
      'h3',
      'h4',
      'h5',
      'h6',
      'table',
      'thead',
      'tbody',
      'tr',
      'td',
      'th',
    ],
    ALLOWED_ATTR: ['href', 'class', 'start', 'data-equation'],
    ALLOW_DATA_ATTR: false,
  })
  for (const link of fragment.querySelectorAll('a')) {
    link.rel = 'noopener noreferrer'
    link.target = '_blank'
  }
  for (const el of fragment.querySelectorAll('[data-equation]')) {
    const { formula, displayMode } = env.formulas[el.dataset.equation]
    try {
      katex.render(formula, el, {
        displayMode,
        trust: false,
        throwOnError: true,
        maxExpand: 500,
        maxSize: 20,
      })
    } catch {
      el.textContent = formula
      el.className = 'math-fallback'
      el.title = 'Could not typeset this equation'
    }
  }
  for (const code of fragment.querySelectorAll('pre > code')) {
    const lang = code.className.replace(/^language-/, '')
    if (lang && hljs.getLanguage(lang)) hljs.highlightElement(code)
  }
  return fragment
}
