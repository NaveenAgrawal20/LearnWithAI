import { build } from 'esbuild'
import { mkdir, readFile, writeFile, readdir, copyFile } from 'node:fs/promises'

const dir = 'learnwithai/static/vendor'
await mkdir(dir + '/fonts', { recursive: true })
const result = await build({
  entryPoints: ['render.js'],
  bundle: true,
  outfile: dir + '/render.js',
  minify: true,
  metafile: true,
  legalComments: 'inline',
  target: 'es2020',
})
const katexDir = 'node_modules/katex/dist'
const css = (await readFile(katexDir + '/katex.css', 'utf8')).replace(
  /format\("woff2"\),[^;]+;/g,
  'format("woff2");',
)
await writeFile(dir + '/math.css', css)
for (const file of await readdir(katexDir + '/fonts')) {
  if (file.endsWith('.woff2'))
    await copyFile(katexDir + '/fonts/' + file, dir + '/fonts/' + file)
}

const packages = new Set()
for (const file of Object.keys(result.metafile.inputs)) {
  const match = file.match(/^node_modules\/((?:@[^/]+\/)?[^/]+)/)
  if (match) packages.add(match[1])
}
let licenses = ''
for (const pkg of [...packages].sort()) {
  const path = 'node_modules/' + pkg
  const files = (await readdir(path)).filter((name) =>
    /^licen[sc]e/i.test(name),
  )
  if (!files.length) throw Error('Missing license for ' + pkg)
  licenses += '\n' + pkg + '\n\n'
  for (const file of files)
    licenses += (await readFile(path + '/' + file, 'utf8')) + '\n'
}
await writeFile(dir + '/LICENSES.txt', licenses)
