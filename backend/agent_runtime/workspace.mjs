// Only this process executes native file/shell tools. Docker supplies /workspace and no credentials.
import { createCodingTools, createGrepTool, createFindTool, createLsTool } from '@earendil-works/pi-coding-agent'

const MAX_OUTPUT_CHARS = 128 * 1024
const TIMEOUT_MS = 80000

function safeTruncateResult(result) {
  if (!result || !Array.isArray(result.content)) return result
  let remaining = MAX_OUTPUT_CHARS
  const content = result.content.map(block => {
    if (!block || block.type !== 'text' || typeof block.text !== 'string') return block
    if (remaining <= 0) return { ...block, text: '[输出过长，已截断]' }
    if (block.text.length <= remaining) {
      remaining -= block.text.length
      return block
    }
    const sliced = block.text.slice(0, remaining) + '\n[输出超过 128KB 限制，已截断；如需大文件全量数据请写入文件并分片读取]'
    remaining = 0
    return { ...block, text: sliced }
  })
  return { ...result, content }
}

let input = ''
for await (const chunk of process.stdin) input += chunk

let timer
try {
  const request = JSON.parse(input)
  const tools = [...createCodingTools('/workspace'), createGrepTool('/workspace'), createFindTool('/workspace'), createLsTool('/workspace')]
  const tool = tools.find((t) => t.name === request.tool)
  if (!tool) throw new Error('Unknown workspace tool')
  const controller = new AbortController()
  timer = setTimeout(() => controller.abort(), TIMEOUT_MS)
  const result = await tool.execute('workspace', request.args, controller.signal)
  clearTimeout(timer)
  process.stdout.write(JSON.stringify(safeTruncateResult(result)))
} catch (error) {
  if (timer) clearTimeout(timer)
  const isAbort = error?.name === 'AbortError' || /abort/i.test(String(error?.message || ''))
  const text = isAbort ? '工作区命令执行超时，已终止。' : String(error?.message || error || '工作区工具执行失败').slice(0, 3000)
  process.stdout.write(JSON.stringify({ content: [{ type: 'text', text }], isError: true }))
}
process.exit(0)
