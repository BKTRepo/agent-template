import { useState } from 'react'
import { Check, ChevronLeft, ChevronRight, MessageCircleQuestion } from 'lucide-react'
import type { Clarification } from '@/api/assistant'

type Props = {
  clarification: Clarification
  submitting: boolean
  onSubmit: (answers: Record<string, string>) => void
}

type Answer = { selected: string[]; custom: string; useCustom: boolean }
const emptyAnswer: Answer = { selected: [], custom: '', useCustom: false }

export default function ClarificationPanel({ clarification, submitting, onSubmit }: Props) {
  const [index, setIndex] = useState(0)
  const [answers, setAnswers] = useState<Record<string, Answer>>({})
  const questions = clarification.questions
  const question = questions[index]
  const answer = answers[question.question] ?? emptyAnswer
  const valueOf = (item: Answer) => [...item.selected, ...(item.useCustom && item.custom.trim() ? [item.custom.trim()] : [])].join(', ')
  const complete = (item: Answer) => !!valueOf(item) && (!item.useCustom || !!item.custom.trim())
  const allComplete = questions.every(item => complete(answers[item.question] ?? emptyAnswer))
  const update = (next: Answer) => setAnswers(current => ({ ...current, [question.question]: next }))
  const choose = (label: string) => {
    if (question.multiSelect) {
      update({ ...answer, selected: answer.selected.includes(label) ? answer.selected.filter(value => value !== label) : [...answer.selected, label] })
    } else update({ selected: [label], custom: '', useCustom: false })
  }
  const chooseCustom = () => update(question.multiSelect ? { ...answer, useCustom: !answer.useCustom } : { selected: [], custom: answer.custom, useCustom: true })
  return <section className="aip-clarify" aria-label="等待回答澄清问题">
    <header className="aip-clarify-header">
      <span className="aip-clarify-icon"><MessageCircleQuestion size={17} /></span>
      <div><strong>需要你补充信息</strong><small>回答后将继续当前任务</small></div>
      <span className="aip-clarify-count">{index + 1} / {questions.length}</span>
    </header>
    <div className="aip-clarify-progress" aria-hidden="true">{questions.map((item, i) => <span key={item.question} className={i === index ? 'current' : complete(answers[item.question] ?? emptyAnswer) ? 'done' : ''} />)}</div>
    <div className="aip-clarify-body">
      <div className="aip-clarify-question"><h3>{question.question}</h3><span>{question.multiSelect ? '可多选' : '单选'}</span></div>
      <div className="aip-clarify-options" role="group" aria-label={question.question}>
        {question.options.map((option, i) => {
          const selected = answer.selected.includes(option.label)
          return <button type="button" className={`aip-clarify-option${selected ? ' selected' : ''}`} key={option.label} aria-pressed={selected} onClick={() => choose(option.label)}>
            <span className="aip-clarify-option-index">{i + 1}</span><span className="aip-clarify-option-copy"><strong>{option.label}</strong>{option.description && <small>{option.description}</small>}</span><span className={`aip-clarify-choice${question.multiSelect ? ' multi' : ''}`}>{selected && <Check size={12} />}</span>
          </button>
        })}
        <button type="button" className={`aip-clarify-option${answer.useCustom ? ' selected' : ''}`} aria-pressed={answer.useCustom} onClick={chooseCustom}>
          <span className="aip-clarify-option-index">{question.options.length + 1}</span><span className="aip-clarify-option-copy"><strong>其他</strong><small>输入你自己的回答</small></span><span className={`aip-clarify-choice${question.multiSelect ? ' multi' : ''}`}>{answer.useCustom && <Check size={12} />}</span>
        </button>
        {answer.useCustom && <textarea className="aip-clarify-custom" aria-label={`回答：${question.question}`} maxLength={4000} placeholder="请输入你的回答…" value={answer.custom} onChange={event => update({ ...answer, custom: event.target.value })} />}
      </div>
    </div>
    <footer className="aip-clarify-footer">
      <span className="aip-clarify-hint">{question.multiSelect ? '可选择多个选项' : '请选择一个选项'}</span>
      <div className="aip-clarify-actions">
        {questions.length > 1 && <><button type="button" className="aip-clarify-arrow" aria-label="上一题" title="上一题" disabled={index === 0} onClick={() => setIndex(index - 1)}><ChevronLeft size={15} /></button><button type="button" className="aip-clarify-arrow" aria-label="下一题" title="下一题" disabled={index === questions.length - 1} onClick={() => setIndex(index + 1)}><ChevronRight size={15} /></button></>}
        <button type="button" className="aip-clarify-next" disabled={!allComplete || submitting} onClick={() => onSubmit(Object.fromEntries(questions.map(item => [item.question, valueOf(answers[item.question] ?? emptyAnswer)])))}>{submitting ? '提交中…' : '提交回答'}</button>
      </div>
    </footer>
  </section>
}
