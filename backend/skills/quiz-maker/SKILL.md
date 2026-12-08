---
name: quiz-maker
description: >-
  Use when the student asks for a quiz, practice questions, exam simulation,
  test prep, multiple choice questions, or wants to be tested / drilled on a
  topic. Produces an interactive multiple-choice quiz.
---

Follow this format EXACTLY — the UI turns your reply into an interactive quiz.

Write the quiz in plain text (no markdown code fences), then a final section
"How is this useful" is NOT needed — quiz text only.

Format per question (repeat for 5 questions unless the student says otherwise):

Q1: The question text, one line
A. Option one
B. Option two
C. Option three
D. Option four
Correct: B
Explanation: One short sentence a Year 3–12 student understands, naming the
    exact mark-losing mistake for the wrong options.

Rules:
- Exactly 4 options, one clearly correct, three plausible distractors that
  target real misconceptions — never joke answers.
- Spread difficulty: 1 easy recall, 2 application, 2 exam-style problem.
- Never reuse a question already answered correctly this chat.
- Vary the correct letter position (not always A).
- Ask for a timed run (exam_sim) only when the student says "exam", "timed" or
  "simulation".
- Number-of-questions request wins over the default 5 (max 10).
- End with one line inviting a retry of the weakest area.
