#!/usr/bin/env node
/**
 * Learner browser driver for scripts/qa_learner.py.
 *
 * This is deliberately not a test-runner spec: it drives the same built app a
 * student uses, keeps screenshots/measurements, and exits nonzero when a real
 * page error, HTTP 5xx, or workflow regression is observed.
 *
 * Credentials arrive through the environment and are never printed.
 */

import { chromium } from '@playwright/test'
import { mkdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import process from 'node:process'

function arg(name, fallback = '') {
  const index = process.argv.indexOf(name)
  return index >= 0 && process.argv[index + 1] ? process.argv[index + 1] : fallback
}

const baseURL = arg('--base-url').replace(/\/$/, '')
const artifacts = arg('--artifacts')
const resultPath = arg('--result')
const email = process.env.ARIA_LEARNER_EMAIL || ''
const password = process.env.ARIA_LEARNER_PASSWORD || ''
const firstRun = process.env.ARIA_LEARNER_FIRST_RUN === '1'
const headed = process.env.ARIA_LEARNER_HEADED === '1'
const timeout = Number(process.env.ARIA_LEARNER_TIMEOUT_MS || 600_000)

if (!baseURL || !artifacts || !resultPath || !email || !password) {
  console.error('missing learner browser configuration')
  process.exit(2)
}

const startedAt = new Date().toISOString()
const result = {
  ok: false,
  first_run: firstRun,
  started_at: startedAt,
  finished_at: null,
  steps: [],
  metrics: {},
  error: '',
  errors: [],
  http_errors: [],
  console_errors: [],
  expected_console_errors: [],
  screenshots: [],
}

let browser
let page

function cleanError(error) {
  const text = String(error?.message || error || 'unknown error')
  return text.replace(/\s+/g, ' ').slice(0, 1_500)
}

function check(condition, message) {
  if (!condition) throw new Error(message)
}

async function writeResult() {
  result.finished_at = new Date().toISOString()
  await mkdir(path.dirname(resultPath), { recursive: true })
  await writeFile(resultPath, JSON.stringify(result, null, 2) + '\n', 'utf8')
}

async function shot(name) {
  if (!page) return
  const file = path.join(artifacts, `${name}.png`)
  try {
    await page.screenshot({ path: file, fullPage: false })
    result.screenshots.push(file)
  } catch {
    // Screenshots are evidence, not a reason to fail the workflow.
  }
}

async function step(name, fn) {
  const started = Date.now()
  try {
    const value = await fn()
    result.steps.push({ name, ok: true, ms: Date.now() - started })
    return value
  } catch (error) {
    result.steps.push({
      name,
      ok: false,
      ms: Date.now() - started,
      error: cleanError(error),
    })
    await shot(`failure-${name.replace(/[^a-z0-9]+/gi, '-').slice(0, 40)}`)
    throw error
  }
}

function bodyText() {
  return page.locator('body').innerText()
}

async function waitForChatReady() {
  await page.locator('#aria-chat-input').waitFor({ state: 'visible', timeout: 90_000 })
}

async function submitLoginForm() {
  const submit = page.locator('form button[type="submit"]')
  await submit.waitFor({ state: 'visible', timeout: 30_000 })
  await page.waitForFunction(
    () => {
      const button = document.querySelector('form button[type="submit"]')
      return button && !button.disabled
    },
    null,
    { timeout: 30_000 },
  )
  await submit.click()
}

async function signInOrRegister() {
  // A logged-out accounts-mode app renders LoginPage at every path except
  // /login; that path is reserved for the post-login redirect.
  await page.goto(`${baseURL}/`, { waitUntil: 'domcontentloaded' })
  await page
    .locator('input[autocomplete="username"]')
    .waitFor({ state: 'visible', timeout: 90_000 })

  if (firstRun) {
    await page.getByRole('button', { name: /new account/i }).click()
    await page.locator('input[type="email"]').fill(email)
    await page.locator('input[autocomplete="name"]').fill('QA Learner')
    await page.locator('input[type="password"]').fill(password)
    await submitLoginForm()
  } else {
    await page.locator('input[autocomplete="username"]').fill(email)
    await page.locator('input[type="password"]').fill(password)
    await submitLoginForm()
  }

  try {
    await waitForChatReady()
  } catch (error) {
    const text = await bodyText()
    if (firstRun && /already|exists|taken|registered/i.test(text)) {
      // A previous first run created the account but did not get as far as
      // writing the marker. Falling back to sign-in makes the next run useful.
      await page.getByRole('button', { name: 'Sign in', exact: true }).first().click()
      await page.locator('input[autocomplete="username"]').fill(email)
      await page.locator('input[type="password"]').fill(password)
      await submitLoginForm()
      await waitForChatReady()
      return 'existing-account-signin'
    }
    throw error
  }
  return firstRun ? 'created-account' : 'signed-in'
}

async function chatAsStudent() {
  const prompt =
    'I am a Year 10 biology student. Explain photosynthesis in 3 short bullet points and give one exam tip.'
  const input = page.locator('#aria-chat-input')
  await input.fill(prompt)
  const chatStarted = Date.now()
  await input.press('Enter')

  await page.waitForFunction(
    () => {
      const composer = document.querySelector('#aria-chat-input')
      const answers = [...document.querySelectorAll('.prose')]
      return (
        composer &&
        composer.getAttribute('placeholder') === 'Ask ARIA' &&
        answers.some((node) => (node.innerText || '').trim().length > 40)
      )
    },
    null,
    { timeout },
  )
  const chatMs = Date.now() - chatStarted
  const answer = (await page.locator('.prose').last().innerText()).trim()
  const wholePage = await bodyText()
  check(!/message failed|something went wrong/i.test(wholePage), 'chat reported a failure')
  check(answer.length >= 40, 'assistant answer was too short')
  check(
    /photosynthesis|chlorophyll|glucose|oxygen|carbon dioxide|light energy|sunlight/i.test(answer),
    'assistant answer did not contain the requested biology concepts',
  )

  const token = await page.evaluate(() => localStorage.getItem('aria_session'))
  check(token && token.startsWith('ses_'), 'session token was not stored')
  const conversations = await page.evaluate(async () => {
    const response = await fetch('/api/chat/conversations', {
      headers: { Authorization: `Bearer ${localStorage.getItem('aria_session')}` },
    })
    let body = null
    try {
      body = await response.json()
    } catch {
      body = null
    }
    return { status: response.status, body }
  })
  check(
    conversations.status === 200 &&
      Array.isArray(conversations.body) &&
      conversations.body.length >= 1,
    'chat conversation was not persisted',
  )

  await shot('chat')
  return { answer, chatMs, conversations: conversations.body.length }
}

async function takeQuiz() {
  await page.goto(`${baseURL}/create`, { waitUntil: 'domcontentloaded' })
  await page.locator('#quiz-topic').waitFor({ state: 'visible', timeout: 90_000 })
  await page.locator('#quiz-topic').fill('Photosynthesis')

  const questionRow = page
    .locator('div.flex.items-center.gap-3')
    .filter({ hasText: 'Questions:' })
    .first()
  if (await questionRow.count()) {
    const three = questionRow.getByRole('button', { name: '3', exact: true })
    if (await three.count()) await three.click()
  }

  await page.getByRole('button', { name: /generate quiz/i }).click()
  await page.waitForFunction(
    () => {
      const text = document.body.innerText
      return (
        /Question 1 of/.test(text) ||
        /No questions generated|Failed to generate|Could not generate|Quiz generation failed/i.test(
          text,
        )
      )
    },
    null,
    { timeout },
  )
  const beforeAnswer = await bodyText()
  check(/Question 1 of/.test(beforeAnswer), 'quiz did not generate a question')

  let answered = 0
  for (let index = 0; index < 10; index += 1) {
    const option = page.locator('button').filter({ hasText: /^[A-D]\)/ }).first()
    if (!(await option.count())) break
    await option.click()
    answered += 1

    const advance = page.getByRole('button', { name: /Next Question|See Results/i })
    if (!(await advance.count())) break
    await advance.click()
    if (await page.getByRole('button', { name: /New Quiz/i }).count()) break
    await page.waitForTimeout(350)
  }

  await page.getByRole('button', { name: /New Quiz/i }).waitFor({
    state: 'visible',
    timeout: 60_000,
  })
  const quizText = await bodyText()
  const score = quizText.match(/\b(\d+)\s*\/\s*(\d+)\b/)

  const sendMissed = page.getByRole('button', { name: /send .*revision flashcards/i })
  let filedMissed = false
  if (await sendMissed.count()) {
    await sendMissed.first().click()
    await page
      .getByText(/added to spaced-repetition flashcards/i)
      .waitFor({ state: 'visible', timeout: 60_000 })
    filedMissed = true
  }

  await shot('quiz')
  return {
    answered,
    score: score ? `${score[1]}/${score[2]}` : 'unknown',
    filedMissed,
  }
}

async function reviewFlashcards() {
  await page.goto(`${baseURL}/create`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: 'Flashcards', exact: true }).click()
  await page
    .getByPlaceholder('What do you want to study?')
    .waitFor({ state: 'visible', timeout: 60_000 })
  await page.getByPlaceholder('What do you want to study?').fill('Cell biology')

  const countRow = page
    .locator('div.flex.items-center.justify-between')
    .filter({ hasText: /Number of cards/i })
    .first()
  if (await countRow.count()) {
    const five = countRow.getByRole('button', { name: '5', exact: true })
    if (await five.count()) await five.click()
  }

  await page.getByRole('button', { name: /generate flashcards/i }).click()
  const card = page.locator('[aria-label="Flashcard — press Enter or Space to flip"]')
  await card.waitFor({ state: 'visible', timeout })

  let reviewed = 0
  for (let index = 0; index < 20; index += 1) {
    if (!(await card.isVisible().catch(() => false))) break
    await card.click()
    const gotIt = page.getByRole('button', { name: /Got It/i })
    await gotIt.waitFor({ state: 'visible', timeout: 30_000 })
    await gotIt.click()
    reviewed += 1
    await page.waitForTimeout(250)
    if (await page.getByText(/Session Complete!/i).isVisible().catch(() => false)) break
  }
  await page.getByText(/Session Complete!/i).waitFor({
    state: 'visible',
    timeout: 60_000,
  })

  const sendAll = page.getByRole('button', { name: /Send all to Spaced Repetition/i })
  if (await sendAll.count()) {
    await sendAll.first().click()
    await page
      .getByText(/sent to Spaced Repetition/i)
      .waitFor({ state: 'visible', timeout: 60_000 })
  }

  await shot('flashcards')
  return { reviewed }
}

async function checkSpacedRepetition() {
  await page.goto(`${baseURL}/spaced`, { waitUntil: 'domcontentloaded' })
  await page.getByText(/Spaced Repetition/i).first().waitFor({
    state: 'visible',
    timeout: 60_000,
  })
  await page.getByText(/Total Cards/i).first().waitFor({
    state: 'visible',
    timeout: 30_000,
  })
  const text = await bodyText()
  const total = text.match(/(\d+)\s*\n?\s*Total Cards/i)
  check(total && Number(total[1]) > 0, 'spaced repetition has no cards')
  await shot('spaced-repetition')
  return { totalCards: Number(total[1]) }
}

async function main() {
  await mkdir(artifacts, { recursive: true })
  browser = await chromium.launch({
    channel: 'chrome',
    headless: !headed,
  })
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
    locale: 'en-AU',
    timezoneId: 'Australia/Sydney',
  })
  page = await context.newPage()
  page.setDefaultTimeout(60_000)
  page.setDefaultNavigationTimeout(90_000)

  page.on('pageerror', (error) => {
    result.errors.push(cleanError(error))
  })
  page.on('console', (message) => {
    if (message.type() !== 'error') return
    const text = message.text().slice(0, 500)
    // The student shell probes /auth/me before login and /admin/config after
    // login. Those 401/403 responses are expected and should not look like
    // application failures in the QA report.
    if (/Failed to load resource.*status of (401|403)\b/i.test(text)) {
      result.expected_console_errors.push(text)
      return
    }
    result.console_errors.push(text)
  })
  page.on('response', (response) => {
    if (response.url().includes('/api/') && response.status() >= 500) {
      result.http_errors.push(
        `${response.request().method()} ${response.url()} -> ${response.status()}`.slice(
          0,
          500,
        ),
      )
    }
  })

  const loginMethod = await step('open student session', signInOrRegister)
  await page.getByText(/Working for you/i).first().waitFor({
    state: 'visible',
    timeout: 30_000,
  })
  await shot('welcome')

  const chat = await step('study with ARIA', chatAsStudent)
  const quiz = await step('take a generated quiz', takeQuiz)
  const cards = await step('review generated flashcards', reviewFlashcards)
  const spaced = await step('verify spaced repetition', checkSpacedRepetition)

  result.metrics = {
    login_method: loginMethod,
    chat_latency_ms: chat.chatMs,
    chat_answer_chars: chat.answer.length,
    conversations: chat.conversations,
    quiz_answered: quiz.answered,
    quiz_score: quiz.score,
    quiz_filed_missed: quiz.filedMissed,
    flashcards_reviewed: cards.reviewed,
    spaced_total_cards: spaced.totalCards,
  }
  result.ok =
    result.steps.every((entry) => entry.ok) &&
    result.errors.length === 0 &&
    result.http_errors.length === 0
}

try {
  await main()
  console.log('learner browser: PASS')
} catch (error) {
  result.ok = false
  result.error = cleanError(error)
  console.log(`learner browser: FAIL: ${result.error}`)
  await shot('failure')
} finally {
  try {
    await writeResult()
  } finally {
    if (browser) await browser.close().catch(() => {})
  }
}

if (!result.ok) process.exitCode = 1
