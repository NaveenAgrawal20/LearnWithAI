'use strict'

// Shared dialogs use main.js's text-only DOM helpers. A source or note may
// contain arbitrary text, so its content never becomes executable markup.
function syncSourceMode() {
  const mode = $('source-mode').value
  const hasBook = mode !== 'web'
  const book = $('book').selectedOptions[0]
  $('book-row').hidden = !hasBook
  $('retrieval').hidden = !hasBook
  $('web-research').hidden = mode === 'books'
  $('source-summary').textContent = $('source-mode').selectedOptions[0].text
  $('source-book').textContent = hasBook && book?.value ? book.text : ''
  $('source-tools').querySelector('summary').title =
    hasBook && book?.value ? 'Sources · ' + book.text : 'Choose study sources'
}

$('source-mode').onchange = () => {
  syncSourceMode()
  delete draft.expanded
  delete draft.pages
  save()
}

function externalSource(ref) {
  const link = node('a', 'Open original source ↗')
  link.href = ref.url
  link.target = '_blank'
  link.rel = 'noopener noreferrer'
  return link
}

function openSource(ref) {
  if (ref.kind !== 'web') return reader(ref.book, ref.page)
  // A separate dialog preserves an in-progress review.
  const dialog = node('dialog', null, 'source-dialog')
  const header = node('header')
  header.append(
    node('h2', pageName(ref) + ' · ' + ref.title),
    button('Close source', () => dialog.close()),
  )
  const content = node('section', null, 'source-content')
  content.append(
    node('small', ref.source_kind + ' · Retrieved ' + ref.retrieved + ' UTC'),
    externalSource(ref),
    node('h3', 'Supporting passage'),
    node('blockquote', ref.text),
    node('small', 'Compare this excerpt with the claim in the answer.'),
  )
  dialog.append(header, content)
  dialog.onclose = () => dialog.remove()
  document.body.append(dialog)
  dialog.showModal()
}

function linkSourceMarkers(container, refs) {
  const web = new Map(
    refs
      .filter((ref) => ref.kind === 'web')
      .map((ref) => ['[W' + ref.web_id + ']', ref]),
  )
  if (!web.size) return
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT)
  const matches = []
  while (walker.nextNode()) {
    const item = walker.currentNode
    if (
      !item.parentElement.closest('pre,code,a,.katex') &&
      /\[W\d+\]/.test(item.data)
    )
      matches.push(item)
  }
  for (const item of matches) {
    const fragment = document.createDocumentFragment()
    for (const part of item.data.split(/(\[W\d+\])/g)) {
      fragment.append(
        web.has(part)
          ? button(part, () => openSource(web.get(part)), 'inline-citation')
          : part,
      )
    }
    item.replaceWith(fragment)
  }
}

function drawWebReview(selected, onChange) {
  const area = $('review-web')
  area.hidden = false
  area.append(node('h3', 'Web sources'))
  if (!topic.web_sources.length) {
    area.append(
      node('p', 'Use Manage web sources to import a passage into this topic.'),
    )
    return
  }
  for (const source of topic.web_sources) {
    const card = node('div', null, 'card')
    const label = node('label')
    const check = node('input')
    check.type = 'checkbox'
    check.checked = selected.has(source.id)
    check.onchange = () => {
      if (check.checked) selected.add(source.id)
      else selected.delete(source.id)
      onChange()
    }
    label.append(check, ' Include W' + source.id + ' · ' + source.title)
    card.append(
      label,
      node('small', source.kind),
      button('Inspect excerpt', () => openSource(webReference(source))),
    )
    area.append(card)
  }
}

function webReference(source) {
  return {
    ...source,
    kind: 'web',
    web_id: source.id,
    source_kind: source.kind,
    text: source.passage,
  }
}

$('web-research').onclick = () => researchDialog()

function researchDialog() {
  openBox('Web sources')
  const topicId = topic.id
  const query = field(
    'Paper search query, sent to Crossref only when you click Search',
    $('question').value.trim().slice(0, 500),
  )
  const url = field('Public source HTTPS URL')
  const results = node('section', null, 'research-results')
  async function add(title, address, passage, kind) {
    await api('topics/' + topicId + '/web', {
      title,
      url: address,
      passage,
      kind,
    })
    if (topic?.id === topicId) await load(topicId)
    researchDialog()
  }
  function showImport(source, kind, defaultPassage = '') {
    openBox('Review source passage')
    const title = field('Title', source.title)
    const address = field('HTTPS URL', source.url)
    const text = field('Exact supporting passage', defaultPassage, 8)
    text.maxLength = 4000
    if (source.candidates?.length) {
      const candidates = node('section', null, 'research-results')
      for (const item of source.candidates) {
        const card = node('div', null, 'card')
        card.append(
          node('p', item),
          button('Use this passage', () => {
            text.value = item
          }),
        )
        candidates.append(card)
      }
      body.append(candidates)
    }
    body.append(
      button('Back to web sources', researchDialog),
      button(
        'Save source',
        () => add(title.value, address.value, text.value, kind),
        'primary',
      ),
    )
  }
  async function lookup(which) {
    results.replaceChildren(
      node(
        'p',
        which === 'papers' ? 'Searching Crossref…' : 'Reading the public page…',
      ),
    )
    try {
      if (which === 'papers') {
        const papers = await api('research/papers', {
          query: query.value.trim(),
        })
        results.replaceChildren(
          node(
            'strong',
            papers.length
              ? 'Crossref scholarly results'
              : 'No scholarly results',
          ),
        )
        for (const paper of papers) {
          const card = node('div', null, 'card')
          card.append(
            externalSource(paper),
            node('strong', paper.title),
            node('small', paper.publisher),
            button('Use publisher URL', () => {
              url.value = paper.url
              url.focus()
            }),
          )
          if (paper.passage)
            card.append(
              button('Review abstract', () =>
                showImport(paper, 'Crossref abstract', paper.passage),
              ),
            )
          else
            card.append(
              node(
                'small',
                'Metadata only. Visit the publisher to select a supporting passage.',
              ),
            )
          results.append(card)
        }
      } else {
        const source = await api('research/preview', {
          url: url.value,
          query: query.value.slice(0, 600),
        })
        showImport(source, 'URL excerpt')
      }
    } catch (error) {
      results.replaceChildren(
        node('p', error.message, 'limit-error'),
        button('Paste an excerpt', () =>
          showImport({ url: url.value }, 'Manually pasted'),
        ),
      )
    }
  }
  body.append(
    button('Search Crossref', () => lookup('papers')),
    button('Preview URL', () => lookup('url')),
    button('Paste an excerpt', () =>
      showImport({ url: url.value }, 'Manually pasted'),
    ),
    results,
    node('h3', 'Saved for this topic'),
  )
  for (const source of topic.web_sources) {
    body.append(
      button(
        'W' + source.id + ' · ' + source.title,
        () => openSource(webReference(source)),
        'list',
      ),
    )
  }
}

async function catalogDialog(folder) {
  openBox('Background PDF indexing')
  const chosen = field(
    'Folder inside the books directory (blank for the root)',
    folder,
  )
  const limit = field('Pilot size', 5, 0, 'number')
  limit.min = 1
  limit.max = 10
  const live = node('section', null, 'catalog-status')
  const full = button('Queue entire folder', async () => {
    openBox('Queue all PDFs in folder?')
    body.append(
      node(
        'p',
        'This scans the selected folder and its subfolders. Indexed PDFs can still be searched.',
      ),
      button('Back', () => catalogDialog(chosen.value)),
      button(
        'Queue all PDFs',
        async () => {
          await job('catalog/scan', { folder: chosen.value, full: true })
          await catalogDialog(chosen.value)
        },
        'primary',
      ),
    )
  })
  async function refresh() {
    const status = await api('catalog')
    if (!live.isConnected || !modal.open) return
    full.disabled = !status.pilot_done
    live.replaceChildren(
      node(
        'p',
        status.paused
          ? 'Paused · progress is saved per PDF batch.'
          : 'Running · search remains available.',
      ),
    )
    for (const entry of status.files) {
      const card = node('div', null, 'card')
      card.append(
        node('strong', entry.path.split(/[\\/]/).at(-1)),
        node(
          'small',
          entry.state +
            ' · ' +
            entry.page +
            '/' +
            entry.total +
            ' pages' +
            (entry.issue ? ' · ' + entry.issue : ''),
        ),
      )
      live.append(card)
    }
  }
  body.append(
    button(
      'Queue pilot PDFs',
      async () => {
        if (limit.reportValidity()) {
          await job('catalog/scan', {
            folder: chosen.value,
            limit: +limit.value,
          })
          await refresh()
        }
      },
      'primary',
    ),
    full,
    button('Resume', async () => {
      await api('catalog/control/resume', {})
      await refresh()
    }),
    button('Pause', async () => {
      await api('catalog/control/pause', {})
      await refresh()
    }),
    button('Return to library', async () => {
      await load(topic?.id)
      await library(chosen.value)
    }),
    live,
  )
  await refresh()
  const timer = setInterval(() => {
    if (!live.isConnected || !modal.open) clearInterval(timer)
    else
      refresh().catch((error) => live.replaceChildren(node('p', error.message)))
  }, 1400)
}

function downloadLink(label, url) {
  const link = node('a', label, 'download-link')
  link.href = url
  return link
}

function downloadText(name, text, mime) {
  const address = URL.createObjectURL(new Blob([text], { type: mime }))
  const link = downloadLink(name, address)
  link.download = name
  document.body.append(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(address), 3000)
}

function openArtifact(artifact) {
  openBox(artifact.name)
  const extension = artifact.name.split('.').at(-1)
  const mime =
    {
      svg: 'image/svg+xml',
      csv: 'text/csv',
      html: 'text/html',
      md: 'text/markdown',
    }[extension] || 'text/plain'
  const turn = topic.history.find((entry) => entry.id === artifact.turn_id)
  if (turn) {
    const model =
      turn.confirmed.model?.split(/[\\/]/).at(-1) ||
      turn.confirmed.models?.join(', ')
    body.append(
      node('small', names[turn.provider] + (model ? ' · ' + model : '')),
    )
  }
  if (extension === 'svg') {
    // Load the SVG as an image. It never becomes part of the app DOM.
    const image = node('img', null, 'artifact-preview')
    image.alt = artifact.name
    const url = URL.createObjectURL(
      new Blob([artifact.content], { type: mime }),
    )
    image.onload = image.onerror = () => URL.revokeObjectURL(url)
    image.src = url
    body.append(image)
  }
  body.append(
    button(
      'Download',
      () => downloadText(artifact.name, artifact.content, mime),
      'primary',
    ),
    button('Copy', () => copy(artifact.content)),
  )
  if (extension === 'md') {
    body.append(button('Use in wiki draft', () => wikiDraftDialog(artifact.id)))
  }
  const source = node('pre', artifact.content)
  if (extension === 'svg' || extension === 'html') {
    const details = node('details')
    details.append(node('summary', 'File source'), source)
    body.append(details)
  } else {
    body.append(source)
  }
}

$('workspace').onclick = () => workspaceDialog()

async function workspaceDialog() {
  openBox('Study exports')
  const path = '/api/topics/' + topic.id
  const create = button('Create with AI', createWithAI, 'primary')
  body.append(
    create,
    node('h3', 'Quick exports'),
    downloadLink('Markdown notes', path + '/export/markdown'),
    downloadLink('Offline HTML notes', path + '/export/html'),
    downloadLink('Mind map SVG', path + '/export/mind-map'),
    downloadLink('Evidence diagram SVG', path + '/export/diagram'),
    button('Chart from CSV', chartDialog),
    button('Export example project', projectDialog),
    node('h3', 'Second Brain'),
    button('Create wiki draft', () => wikiDraftDialog()),
    button('Concepts, sources and backlinks', wikiIndexDialog),
  )
  const drafts = await api('topics/' + topic.id + '/wiki')
  if (!modal.open || !create.isConnected) return
  for (const draft of drafts) {
    body.append(
      button(
        (draft.applied ? 'Applied · ' : 'Draft · ') + draft.target,
        () => wikiReview(draft.id),
        'list',
      ),
    )
  }
}

const artifactFormats = {
  'mind-map': {
    label: 'Mind map SVG',
    prompt:
      'Return only JSON. Set title to the topic and branches to an array of 1 to 8 objects. In each branch, set label to its name and children to an array of up to 4 short example or detail strings. Give each requested branch its own object. Keep titles and labels under 90 characters and details under 160 characters.',
  },
  diagram: {
    label: 'Process diagram SVG',
    prompt:
      'Return only JSON. Set title to the process name and steps to an array of 2 to 8 objects in order. In each step, set label to its name and detail to one short plain-text explanation. Keep titles and labels under 90 characters and details under 160 characters.',
  },
  markdown: {
    label: 'Markdown notes',
    prompt:
      'Write a standalone study note in Markdown, using headings, examples, and inline source citations where available.',
  },
  html: {
    label: 'Offline HTML notes',
    prompt:
      'Write a standalone study note in Markdown with headings and inline source citations. The app will convert it to offline HTML.',
  },
  code: {
    label: 'Code example',
    prompt:
      'Write an annotated code example in fenced Markdown. Include dependencies, sample inputs, expected output, and a small validation step. Keep all code for review.',
  },
  wiki: {
    label: 'Wiki-ready Markdown',
    prompt:
      'Write a reusable concept note in Markdown. Include a short definition, an example, pitfalls, and sources when available. Use [[Wiki links]] only for related pages the user names.',
  },
}

function createWithAI() {
  openBox('Create with AI')
  const format = node('select')
  for (const [kind, item] of Object.entries(artifactFormats))
    format.add(new Option(item.label, kind))
  const formatLabel = node('label', 'Artifact')
  formatLabel.append(format)

  const provider = node('select')
  for (const entry of $('provider').options) {
    if (!entry.disabled && entry.value !== 'extract')
      provider.add(new Option(entry.text, entry.value))
  }
  const current = $('provider').value
  provider.value = current === 'extract' ? 'manual' : current
  if (!provider.value) provider.selectedIndex = 0
  const providerLabel = node('label', 'Provider')
  providerLabel.append(provider)
  const model = node('small')
  const settings = () => (provider.value === current ? { ...options } : {})
  provider.onchange = () => {
    model.textContent = ['manual', 'claude_manual'].includes(provider.value)
      ? 'Choose a model in the chat where you paste the brief.'
      : settings().model
        ? 'Model · ' + settings().model
        : 'Provider default model · Select this provider and use Options in the composer to set an exact model.'
  }
  provider.onchange()
  body.append(formatLabel, providerLabel, model)
  const instruction = field('What should it make?', '', 4)
  instruction.maxLength = 5500
  instruction.placeholder =
    'Example: Show how grouped validation prevents data leakage, using two visits from the same patient.'
  const includeHistory = field(
    'Include topic goal and recent discussion',
    true,
    0,
    'checkbox',
  )
  const reviewButton = button(
    'Review brief',
    async () => {
      const request = instruction.value.trim()
      if (!request) throw Error('Describe what you want to create.')
      reviewButton.disabled = true
      try {
        await review({
          kind: format.value,
          question: request,
          provider: provider.value,
          settings: settings(),
          includeHistory: includeHistory.checked,
          origin: reviewButton,
        })
      } finally {
        reviewButton.disabled = !provider.value
      }
    },
    'primary',
  )
  reviewButton.disabled = !provider.value
  if (!provider.value)
    model.textContent =
      'Enable a model provider or manual handoff in app settings.'
  body.append(reviewButton)
  instruction.focus()
}

function chartDialog() {
  openBox('Chart from CSV')
  const csv = field(
    'CSV with label,value columns',
    'label,value\nExample A,2\nExample B,3',
    7,
  )
  const illustrative = field('Data is illustrative', true, 0, 'checkbox')
  body.append(
    button(
      'Save SVG and source CSV',
      async () => {
        await api('topics/' + topic.id + '/chart', {
          csv_text: csv.value,
          illustrative: illustrative.checked,
        })
        modal.close()
        tab = 'artifacts'
        await load()
      },
      'primary',
    ),
  )
}

function projectDialog() {
  openBox('Export example project')
  const selected = node('select')
  selected.append(new Option('Choose a saved code artifact', ''))
  for (const item of topic.artifacts.filter((x) =>
    /\.(py|js|ts|r|sql|ps1|sh|ipynb)$/i.test(x.name),
  )) {
    selected.append(new Option(item.name, String(item.id)))
  }
  const title = node('label', 'Start with a saved code artifact')
  title.append(selected)
  body.append(title)
  const files = field(
    'Project files as JSON with path and content fields',
    JSON.stringify(
      [
        {
          path: 'requirements.txt',
          content: '# Add required dependencies here\n',
        },
      ],
      null,
      2,
    ),
    8,
  )
  selected.onchange = () => {
    const item = topic.artifacts.find((x) => x.id === +selected.value)
    if (item)
      files.value = JSON.stringify(
        [
          { path: item.name, content: item.content },
          {
            path: 'requirements.txt',
            content: '# Add required dependencies here\n',
          },
        ],
        null,
        2,
      )
  }
  const setup = field(
    'Setup commands',
    'py -m venv .venv\n.\\.venv\\Scripts\\python.exe -m pip install -r requirements.txt',
    3,
  )
  const inputs = field('Expected inputs', 'No external inputs.', 2)
  const outputs = field('Expected outputs', '', 2)
  const validate = field('Validation command and expected result', '', 3)
  body.append(
    node(
      'small',
      'The ZIP includes your files, README and execution record. Review setup commands before using them.',
    ),
    button(
      'Download project ZIP',
      async () => {
        let manifest
        try {
          manifest = JSON.parse(files.value)
        } catch {
          throw Error('Enter valid JSON for the project files.')
        }
        const response = await fetch('/api/topics/' + topic.id + '/project', {
          method: 'POST',
          headers: { 'X-Study': '1', 'Content-Type': 'application/json' },
          body: JSON.stringify({
            files: manifest,
            setup: setup.value,
            inputs: inputs.value,
            outputs: outputs.value,
            validation: validate.value,
          }),
        })
        if (!response.ok) {
          const data = await response.json()
          throw Error(
            typeof data.detail === 'string'
              ? data.detail
              : data.detail?.[0]?.msg || 'Check the project fields.',
          )
        }
        const address = URL.createObjectURL(await response.blob())
        const link = downloadLink('Project ZIP', address)
        link.download = decodeURIComponent(
          response.headers.get('Content-Disposition').split("UTF-8''")[1],
        )
        document.body.append(link)
        link.click()
        link.remove()
        setTimeout(() => URL.revokeObjectURL(address), 3000)
        modal.close()
        tab = 'artifacts'
        await load()
      },
      'primary',
    ),
  )
}

function wikiDraftDialog(artifactId = null) {
  openBox('Create Second Brain draft')
  const kind = node('select')
  for (const [value, label] of [
    ['concept', 'Concept'],
    ['book', 'Book source'],
    ['paper', 'Paper source'],
    ['docs', 'Documentation source'],
    ['map', 'Index map'],
  ]) {
    kind.add(new Option(label, value))
  }
  const fieldLabel = node('label', 'Note type')
  fieldLabel.append(kind)
  body.append(fieldLabel)
  const title = field('Page title', topic.title)
  const links = field('Related wiki page names, one per line', '', 4)
  body.append(
    node(
      'small',
      'A Markdown draft goes into 00_inbox. You can review and edit it before applying it to the canonical page.',
    ),
    button(
      'Save inbox draft',
      async () => {
        const draft = await api('topics/' + topic.id + '/wiki', {
          kind: kind.value,
          title: title.value,
          artifact_id: artifactId,
          related: links.value
            .split('\n')
            .map((s) => s.trim())
            .filter(Boolean),
        })
        await wikiReview(draft.id)
      },
      'primary',
    ),
  )
}

async function wikiReview(id) {
  const draft = await api('wiki/' + id)
  openBox(draft.applied ? 'Applied wiki draft' : 'Review wiki draft')
  body.append(node('small', draft.inbox), node('strong', draft.target))
  const text = field('Proposed Markdown', draft.proposed, 14)
  if (draft.applied) {
    text.readOnly = true
    return
  }
  const comparison = node('pre')
  let reviewed = null
  const accept = button(
    'Accept canonical changes',
    async () => {
      if (!reviewed || reviewed.text !== text.value)
        throw Error('Review the diff again before accepting.')
      const result = await api('wiki/' + id + '/apply', {
        text: text.value,
        reviewed_diff: reviewed.diff,
      })
      openBox('Canonical note saved')
      body.append(
        node('p', result.target),
        button('Back to study exports', workspaceDialog),
      )
    },
    'primary',
  )
  accept.disabled = true
  text.oninput = () => {
    reviewed = null
    accept.disabled = true
    comparison.textContent = ''
  }
  body.append(
    button('Show diff', async () => {
      const submitted = text.value
      const result = await api('wiki/' + id + '/review', { text: submitted })
      if (submitted !== text.value) return
      reviewed = { text: submitted, diff: result.diff }
      comparison.textContent = result.conflict
        ? 'The canonical file changed. Create a fresh draft.'
        : result.diff || 'No changes'
      accept.disabled = result.conflict || !result.diff
    }),
    accept,
    comparison,
  )
}

async function wikiIndexDialog() {
  openBox('Second Brain index and backlinks')
  const entries = await api('wiki/index')
  const query = field('Filter by note title')
  const list = node('section', null, 'research-results')
  function draw() {
    list.replaceChildren()
    for (const item of entries.filter((x) =>
      x.name.toLowerCase().includes(query.value.trim().toLowerCase()),
    )) {
      const note = node('details')
      note.append(
        node('summary', item.name),
        node('small', item.path),
        node(
          'p',
          item.backlinks.length
            ? 'Backlinks from ' + item.backlinks.join(', ')
            : 'No backlinks found',
        ),
      )
      list.append(note)
    }
  }
  query.oninput = draw
  draw()
  body.append(list)
}
