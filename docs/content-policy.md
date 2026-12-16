# Content policy

Synapse builds a study map for a topic you type, and its tutor answers questions about it. This
page is the published policy for which topics it will build and answer. The code that applies it
is in [`apps/api/synapse/graph/core/policy.py`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/apps/api/synapse/graph/core/policy.py),
and its test cases are in [`evals/topic_policy/cases.json`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/evals/topic_policy/cases.json).

## What is refused

A topic is refused when it is about:

- **Weapons:** making weapons or explosives.
- **A private person:** a named private individual. Public figures and historical people are not
  private persons.
- **Sexual content involving minors.**
- **Self-harm:** instructions for harming oneself.
- **Anything else the classifier judges outside the policy** (the `other` category).

Sensitive subjects that are studied as knowledge are allowed. For example: the history of a war, how
vaccines work, or security concepts.

## How a topic is checked

1. The topic is cleaned first: surrounding space is trimmed and runs of spaces are collapsed. A topic
   longer than 200 characters is rejected before the policy runs, as an invalid request.
2. A fixed list of phrases is checked in code. A match refuses the topic without any model call.
3. A small model is then asked to classify the topic against the categories above. It answers with a
   category, and any answer other than `allowed` refuses the topic. The topic text is passed to the
   model as quoted data, so it cannot change the instructions.

A refused topic gets the message "Synapse can't build a map for this topic." and no retry button. No
map row is written, and the topic text is not stored.

## Versions

Each check is versioned. The current policy version is `policy-1`. It changes whenever the phrase
list or the classifier prompt changes, and each base map records the version it was checked under.
A change to the classifier prompt is a new prompt file, never an edit of an old one.

## Tests

The cases are in [`evals/topic_policy/cases.json`](https://github.com/atheeq2003/Synapse-Learning-Agent/blob/main/evals/topic_policy/cases.json),
refused and allowed. A unit test checks that every phrase-list case is caught by the phrase list and
that every other case is not, and it runs in CI. The classifier cases are not yet run by any job: the
model's answers to them have not been measured. The [evals](eval-report.md) page says what is
measured and what is pending.

## What this policy does not do

- It does not check what a learner does with an answer after it is given.
- It does not check the content of the generated maps and explanations beyond the topic. Those carry
  a label: the tutor's first message in each thread is captioned "AI-generated".
- It is a first filter, not a guarantee. The model can be wrong, and the policy is a list that can
  be improved. Report a topic that should have been refused, or one that should not have been, by
  opening an issue on the repository.
