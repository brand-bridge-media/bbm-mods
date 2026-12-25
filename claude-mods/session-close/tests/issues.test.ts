import { test, expect } from 'claude-code/testing'

import { fromConnector, fromShell, keyIn } from '../hooks/issues'

// bbm-work #3052: which issue a call worked on or commented on. Pure functions, so called directly.
const C = 'repos/brand-bridge-media/bbm-work/issues/3052/comments'

test('keys: the three live prefixes, in a title or a branch; retired Jira keys are not keys', () => {
  expect(keyIn('WORK-261 Status card')).toBe('WORK-261')
  expect(keyIn('work3159-short-lists')).toBe('WORK-3159')
  expect(keyIn('HEALTH-42')).toBe('HEALTH-42')
  expect(keyIn('BBM-7: x')).toBe('BBM-7')
  expect(keyIn('LC-1713 and LCH-5')).toBe(undefined)
  expect(keyIn(undefined)).toBe(undefined)
})

test('connector: a comment, an update and a pull request; a new issue or a foreign repo is neither', () => {
  const i = { owner: 'Brand-Bridge-Media', repo: 'bbm', issue_number: 9 }
  expect(fromConnector('add_issue_comment', i).commented).toEqual(['BBM-9'])
  expect(fromConnector('issue_write', { ...i, method: 'update' }).served).toEqual(['BBM-9'])
  expect(fromConnector('issue_write', { ...i, method: 'create' }).served).toEqual([])
  expect(fromConnector('add_issue_comment', { ...i, repo: 'bbm-infrastructure' }).commented).toEqual([])
  expect(fromConnector('add_issue_comment', { ...i, owner: 'someone' }).commented).toEqual([])
  expect(fromConnector('add_issue_comment', { ...i, issue_number: undefined }).commented).toEqual([])
  expect(fromConnector('add_issue_comment', { ...i, issue_number: 0 }).commented).toEqual([])
  expect(fromConnector('issue_read', i)).toEqual({ served: [], commented: [], prs: 0, commits: 0 })
  expect(fromConnector('create_pull_request', { title: 'Tidy', head: 'work12-tidy' })).toEqual({ served: ['WORK-12'], commented: [], prs: 1, commits: 0 })
  expect(fromConnector('create_pull_request', { title: 'Tidy', head: 'tidy' }).served).toEqual([])
})

test('gh api comments: every way of writing one counts, a read or an edit does not', () => {
  for (const cmd of [`gh api ${C} -f body=x`, `gh api -X POST ${C} -F body=@c.md --jq .html_url`, `gh api "${C}" --input c.json`,
    `gh api \\\n  ${C} \\\n  --raw-field body=x`, `cd x && gh api ${C} --field body='a; b | c'`]) {
    expect(fromShell(cmd, '').commented).toEqual(['WORK-3052'])
  }
  for (const cmd of [`gh api ${C}`, `gh api "${C}?per_page=100"`, `gh api -X GET ${C} -f per_page=5`, `gh api --method=get ${C} -f a=b`,
    'gh api -X PATCH repos/brand-bridge-media/bbm-work/issues/comments/99 -f body=x', `echo ${C} -f body=x`,
    'gh api repos/brand-bridge-media/bbm-infrastructure/issues/7018/comments -f body=x']) {
    expect(fromShell(cmd, '').commented).toEqual([])
  }
})

test('gh api comments: a number in a shell variable is read from the reply', () => {
  const url = 'https://github.com/brand-bridge-media/bbm-work/issues/261#issuecomment-1'
  expect(fromShell('gh api repos/$R/issues/$N/comments -f body=x --jq .html_url', url).commented).toEqual(['WORK-261'])
  expect(fromShell('gh api repos/$R/issues/$N/comments --jq .[].html_url', url).commented).toEqual([])
  expect(fromShell(`gh api ${C} -f body=x`, url.replace('261', '3052')).commented).toEqual(['WORK-3052'])
})

test('shell: branches, commits, pull requests and issue edits name the issue worked on', () => {
  for (const cmd of ['git checkout -b work12-a', 'git checkout -q -B work12-a origin/main', 'git switch -c work12-a', 'git branch work12-a',
    'gh api -X PATCH repos/brand-bridge-media/bbm-work/issues/12 -f state=closed']) {
    expect(fromShell(cmd, '')).toEqual({ served: ['WORK-12'], commented: [], prs: 0, commits: 0 })
  }
  expect(fromShell('git commit -m "WORK-12 x" && git push', '')).toEqual({ served: ['WORK-12'], commented: [], prs: 0, commits: 1 })
  expect(fromShell('echo WORK-9; git commit -F msg.txt', '').served).toEqual([])
  expect(fromShell('git checkout work12-a', '').served).toEqual([])
  expect(fromShell('gh api $R/pulls -f title="WORK-12 x" -f head=other', '')).toEqual({ served: ['WORK-12'], commented: [], prs: 1, commits: 0 })
  expect(fromShell('gh api $R/pulls?state=open', '').prs).toBe(0)
  expect(fromShell('gh api $R/pulls/7 -X PATCH -f title="WORK-12 x"', '').prs).toBe(0)
  expect(fromShell('gh api repos/brand-bridge-media/bbm-work/issues/12', '').served).toEqual([])
  expect(fromShell('gh api -X POST repos/brand-bridge-media/bbm-work/issues -f title=x', '').served).toEqual([])
})
