import { useState } from 'react'
import { answerQuestion, type UserQuestion } from '@/api/skillCreator'
import { chatFileExtensions, chatFileLimits } from '@/api/assistant'
import { validateResourceFiles } from '@/lib/skillForm'
import './skillCreator.css'

export default function UserQuestionCard({ question }: { question: UserQuestion }) {
  const [answers, setAnswers] = useState<Record<string, string | string[]>>({})
  const [files, setFiles] = useState<File[]>([]), [busy, setBusy] = useState(false), [submitted, setSubmitted] = useState(false), [error, setError] = useState('')
  const pending = question.status === 'pending' && !submitted
  async function submit() {
    setBusy(true); setError('')
    try { await answerQuestion(question.id, answers, '', files); setSubmitted(true) }
    catch (reason) { setError((reason as Error).message) } finally { setBusy(false) }
  }
  return <section className="creator-question" aria-label="澄清问题">
    <strong>{pending ? '请补充以下信息，提交后继续' : question.status === 'cancelled' || question.status === 'expired' ? '该问题已结束' : '回答已提交'}</strong>
    {question.questions.map((item, index) => <fieldset key={item.question} disabled={!pending || busy}><legend>{item.question}</legend>
      {item.options?.map(option => <label className="creator-choice" key={option.label}><input type={item.multiSelect ? 'checkbox' : 'radio'} name={`${question.id}-${index}`} checked={item.multiSelect ? Array.isArray(answers[item.question]) && answers[item.question].includes(option.label) : answers[item.question] === option.label} onChange={event => setAnswers(previous => {
        const old = previous[item.question], values = Array.isArray(old) ? old : []
        return { ...previous, [item.question]: item.multiSelect ? event.target.checked ? [...values, option.label] : values.filter(value => value !== option.label) : option.label }
      })} /><span>{option.label}{option.description && <small>{option.description}</small>}</span></label>)}
      <textarea aria-label={`补充回答：${item.question}`} placeholder="也可以直接输入你的回答" maxLength={10000} value={typeof answers[item.question] === 'string' && !item.options?.some(option => option.label === answers[item.question]) ? answers[item.question] as string : ''} onChange={event => setAnswers(previous => ({ ...previous, [item.question]: event.target.value }))} />
      {!pending && question.answers?.[item.question] && <p>{question.answers[item.question]}</p>}
    </fieldset>)}
    {pending && <><label className="creator-attachment">补充文件<input type="file" multiple accept={chatFileExtensions.join(',')} disabled={busy} onChange={event => {
      const selected = [...files, ...Array.from(event.target.files || [])]
      const result = validateResourceFiles(selected, [], chatFileExtensions, chatFileLimits)
      setError(result.errors.join('；'))
      setFiles(result.accepted); event.target.value = ''
    }} /></label>{files.map((file, index) => <span className="creator-file-tag" key={index}>{file.name}<button disabled={busy} onClick={() => setFiles(previous => previous.filter((_, i) => index !== i))} aria-label={`移除 ${file.name}`}>×</button></span>)}
      <button className="button primary small" disabled={busy || question.questions.some(item => !answers[item.question] || !answers[item.question].length)} onClick={() => void submit()}>{busy ? '正在提交…' : '提交并继续'}</button></>}
    {error && <p role="alert" className="error-banner">{error}</p>}
  </section>
}
