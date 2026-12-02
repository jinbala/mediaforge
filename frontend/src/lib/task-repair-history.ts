import type { Asset, ImageRepairRequest, JobItem } from '@/types/job'

type ImageSlot = Pick<Asset, 'sku_id' | 'output_type' | 'platform'>

export type ImageAttemptPrompt = {
  prompt: string
  startedAt?: string
  execution: 'called' | 'not-called' | 'unknown'
}

export function getSlotRepairHistory(items: readonly JobItem[], { sku_id, output_type, platform }: ImageSlot) {
  const context = items.find(item => item.sku_id === sku_id)?.generation_context
  const requests = new Map<string, ImageRepairRequest>()
  const prompts: ImageAttemptPrompt[] = []

  if (context && platform) {
    const legacy = context.repair_request
    for (const request of [...(context.repair_history ?? []), ...(legacy ? [legacy] : [])]) {
      if (!requests.has(request.id)) requests.set(request.id, request)
    }

    for (const attempt of context.image_attempts ?? []) {
      if (attempt.output_type !== output_type || attempt.platform !== platform ||
        typeof attempt.prompt !== 'string' || !attempt.prompt.trim()) continue

      const called = (typeof attempt.image_calls === 'number' && attempt.image_calls > 0) ||
        (typeof attempt.file_path === 'string' && !!attempt.file_path.trim())
      prompts.push({
        prompt: attempt.prompt,
        startedAt: typeof attempt.started_at === 'string' ? attempt.started_at : undefined,
        execution: called ? 'called' : attempt.image_calls === 0 ? 'not-called' : 'unknown',
      })
    }
  }

  const slotRequests = [...requests.values()].filter((request) => {
    const platforms = request.outputs[output_type]
    return platform !== null && Array.isArray(platforms) && platforms.includes(platform)
  })
  const lastCalled = prompts.findLastIndex(attempt => attempt.execution === 'called')
  const preferredPromptIndex = lastCalled < 0 ? prompts.length - 1 : lastCalled

  return {
    latestRequest: slotRequests.at(-1),
    earlierRequests: slotRequests.slice(0, -1).reverse(),
    preferredPrompt: prompts.at(preferredPromptIndex),
    otherPrompts: prompts.filter((_, index) => index !== preferredPromptIndex).reverse(),
  }
}
