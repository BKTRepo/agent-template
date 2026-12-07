import { useState } from 'react'
import { answerQuestion, type UserQuestion } from '@/api/skillCreator'
import ClarificationPanel from './ClarificationPanel'

export default function UserQuestionCard({ question }: { question: UserQuestion }) {
  const [busy, setBusy] = useState(false)
  const [submitted, setSubmitted] = useState(false)
  const [error, setError] = useState('')
  const pending = question.status === 'pending' && !submitted
  if (!pending) return null
  const clarification = {
    id: question.id,
    questions: question.questions.map(item => ({
      question: item.question,
      header: item.header ?? '',
      multiSelect: item.multiSelect ?? false,
      options: (item.options ?? []).map(option => ({ label: option.label, description: option.description ?? '' })),
    })),
  }
  return <>
    <ClarificationPanel key={question.id} clarification={clarification} submitting={busy} onSubmit={answers => {
      setBusy(true); setError('')
      void answerQuestion(question.id, answers).then(() => { setSubmitted(true) })
        .catch(reason => setError((reason as Error).message)).finally(() => setBusy(false))
    }} />
    {error && <p role="alert" className="error-banner">{error}</p>}
  </>
}
