import { ElMessage } from 'element-plus'
import api from './client'

export const feedbackFileLimit = 10
export const feedbackFileSize = 50 * 1024 * 1024

export function submitWithAttachments(url, data, files = [], method = 'post') {
  return submitFeedbackGroups(url, data, [files], method)
}

export { submitWithAttachments as submitFeedback }

export async function submitFeedbackGroups(url, data, groups, method = 'post') {
  const send = api[method]
  const count = groups.reduce((sum, files) => sum + files.length, 0)
  if (!count) return send(url, data)
  if (count > feedbackFileLimit) {
    const message = `每次提交最多上传 ${feedbackFileLimit} 个附件`
    ElMessage.warning(message)
    throw new Error(message)
  }
  const body = new FormData()
  body.append('payload', JSON.stringify(data))
  groups.forEach((files, index) => {
    for (const file of files) body.append(index ? `files-${index}` : 'files', file)
  })
  return send(url, body, { timeout: 180000 })
}
