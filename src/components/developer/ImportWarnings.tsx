export default function ImportWarnings({ warnings = [] }: { warnings?: string[] }) {
  if (!warnings.length) return null
  return <div role="status" aria-label="导入提示" className="helper-text">
    {warnings.map((message, index) => <p key={index}>{message}</p>)}
  </div>
}
