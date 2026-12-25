import { expect, it } from 'vitest'
import { parseDiff } from './diff'

it('keeps before and after line numbers separate across multiple hunks', () => {
  const [file] = parseDiff(
    [
      'diff --git a/shop/app.py b/shop/app.py',
      '--- a/shop/app.py',
      '+++ b/shop/app.py',
      '@@ -2,3 +2,4 @@',
      ' unchanged',
      '-old',
      '+new',
      '+extra',
      ' unchanged',
      '@@ -12 +13 @@ def price():',
      '-old',
      '+new',
      '',
    ].join('\r\n'),
  )
  expect(file).toMatchObject({ path: 'shop/app.py', added: 3, deleted: 2 })
  expect(file.rows[5]).toEqual({ kind: 'plain', before: 4, after: 5, text: 'unchanged' })
  expect(file.rows.at(-1)).toEqual({ kind: 'add', after: 13, text: 'new' })
})
it('distinguishes body lines that look like file headers from new files', () => {
  const files = parseDiff(
    [
      '--- a/doc.md',
      '+++ b/doc.md',
      '@@ -1 +1 @@',
      '--- before',
      '+++ after',
      '--- /dev/null',
      '+++ b/new.py',
      '@@ -0,0 +1 @@',
      '+print(1)',
      '--- a/old.py',
      '+++ /dev/null',
      '@@ -1 +0,0 @@',
      '-gone',
    ].join('\n'),
  )
  expect(files).toHaveLength(3)
  expect(files[0].rows[2]).toEqual({ kind: 'add', after: 1, text: '++ after' })
  expect(files[1]).toMatchObject({ path: 'new.py', added: 1, created: true })
  expect(files[2]).toMatchObject({ path: 'old.py', deleted: 1, removed: true })
})
it('does not invent a patch from blank or unexpected text', () => {
  expect(parseDiff('')).toEqual([])
  expect(parseDiff('hello <img src=x>')).toEqual([])
})
