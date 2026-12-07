import { ArrowDownToLine, ExternalLink, RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  activeAmazonRun, amazonArchiveSampleId, amazonCollectionRange, amazonEvidenceSampleId,
  amazonRunLabels, amazonStepLabels, amazonTime, downloadAmazonFile, formatAmazonStoreSamples,
  revealAmazonSample,
  type AmazonEvidence, type AmazonRetryTarget, type AmazonRun,
} from '@/lib/amazon-research'

const stageLabels: Record<string, string> = {
  queue: '派发任务', section: '采集店铺栏目', translation: '补充中文字段', listing_dates: '核对公开上架日期',
  competition: '采集公开竞品', revenue: '核对公开购买提示', growth: '核对增长与风险样本', report: '生成结果',
  boards: '采集类目榜单', 'category-analysis': '生成类目专题', product: '采集商品详情',
  'product-search': '采集关键词样本', 'product-competitors': '读取竞品详情',
  'product-reviews': '采集评论样本', 'product-analysis': '生成九个专题',
}
const roleLabels: Record<string, string> = {
  home: '首页', new: '新品', popular: '畅销', about: '关于我们', collection: '合集', category: '栏目',
  main: '主榜', child: '自动发现子榜', manual: '指定子榜', product: '商品详情',
  search: '关键词搜索', competitor: '竞品详情', reviews: '星级/近期评论', analysis: '专题分析',
}
const retryable = (item: AmazonEvidence) => (
  ['pending', 'failed', 'incomplete'].includes(item.status)
  && !['sample_limit', 'duplicate', 'store_mismatch', 'board_mismatch', 'no_product_inputs'].includes(item.code ?? '')
)

export function AmazonRunDetails({ run, busy, pollError, onRetry }: {
  run: AmazonRun
  busy: boolean
  pollError: string
  onRetry: (target: AmazonRetryTarget, key?: string) => void
}) {
  const snapshot = run.snapshot
  const range = amazonCollectionRange(run)
  const active = activeAmazonRun(run)
  const pending = range.section_status_counts.pending
  const canRetry = !active && run.attempt < 6
  const isStore = run.mode === 'store'
  const isProduct = run.mode === 'product'
  const productItems = snapshot.evidence.filter((item) => ['product', 'search', 'competitor', 'reviews', 'analysis'].includes(item.kind))
  const productDone = productItems.filter((item) => ['success', 'empty'].includes(item.status)).length
  return (
    <section className="space-y-3 rounded-lg border bg-card p-4" aria-label="调研任务进度">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-medium">{isStore ? '店铺栏目采集' : isProduct ? '单品深度调研进度' : '类目榜单调研进度'}</h3>
        <span role="status" className="text-sm">
          {amazonRunLabels[run.status]} · {stageLabels[run.stage] ?? '恢复采集'}
          {isProduct && productItems.length > 0 && ' · ' + productDone + '/' + productItems.length + ' 个子项'}
          {range.section_count > 0 && ' · ' + (range.section_count - pending) + '/' + range.section_count + (isStore ? ' 个栏目' : ' 个榜单')}
        </span>
      </div>
      <p className="break-all text-xs text-muted-foreground">
        Amazon 美国站 · 任务 {run.id} · 第 {run.attempt} 次处理 · {amazonTime(run.updated_at)}
      </p>
      {(pollError || run.error) && <p role="alert" className="text-sm text-destructive">{pollError || run.error}</p>}
      {snapshot.evidence.some((item) => item.code === 'no_product_inputs') && (
        <p className="text-sm text-muted-foreground">
          此项缺少商品输入，无法单独重试。请在上方调研表单核对商品来源（ASIN 或商品链接）及补充调研条件，再重新开始调研。
        </p>
      )}

      <div className="flex flex-wrap items-center gap-2">
        {snapshot.store_root && (
          <a href={snapshot.store_root} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-primary">
            店铺首页 <ExternalLink className="size-3" aria-hidden="true" />
          </a>
        )}
        {isStore && snapshot.evidence.length > 0 && (
          <Button variant="outline" size="sm" onClick={() => downloadAmazonFile(formatAmazonStoreSamples(run), run.id + '-samples.json', 'application/json')}>
            <ArrowDownToLine aria-hidden="true" />下载栏目采集记录
          </Button>
        )}
        {canRetry && ['queue_failed', 'interrupted'].includes(run.status) && (
          <Button variant="outline" size="sm" onClick={() => onRetry('resume')} disabled={busy}>
            <RotateCcw aria-hidden="true" />从已保存进度恢复
          </Button>
        )}
      </div>

      {range.section_count > 0 && (
        <p className="text-xs text-muted-foreground">
          本次 {range.raw_card_count} 条{isStore ? '栏目' : '榜单'}卡片 · {range.unique_asin_count} 个去重 ASIN
        </p>
      )}
      {snapshot.translation_missing.length > 0 && (
        <p className="text-xs text-muted-foreground">未取得译文的原文字段共 {snapshot.translation_missing.length} 个。</p>
      )}
      {snapshot.notes.map((note) => <p className="text-xs text-muted-foreground" key={note}>{note}</p>)}
      {snapshot.evidence.length > 0 && (
        <ul className="divide-y rounded-md border">
          {snapshot.evidence.map((item) => (
            <li key={item.key} id={'evidence-' + item.key} className="scroll-mt-5 p-3 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <a href={item.final_url ?? item.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-medium text-primary">
                  {item.title_zh ?? item.title} <ExternalLink className="size-3 shrink-0" aria-hidden="true" />
                </a>
                {canRetry && !['queue_failed', 'interrupted'].includes(run.status) && retryable(item) && (
                  <Button variant="ghost" size="sm" disabled={busy} onClick={() => onRetry('failed', item.key)}>
                    <RotateCcw aria-hidden="true" />重试此项
                  </Button>
                )}
              </div>
              {item.title_zh && <p className="text-xs text-muted-foreground" lang="en">{item.title}</p>}
              <p className="mt-1 text-xs text-muted-foreground">
                {(item.role && roleLabels[item.role]) || roleLabels[item.kind] || (item.kind === 'section' ? '栏目' : '搜索联想')}
                {' · ' + amazonStepLabels[item.status] + ' · ' + item.method}
                {item.observed_count !== null && ' · ' + item.observed_count + ' 个样本'}
                {item.collected_at && ' · ' + amazonTime(item.collected_at)}
                {item.attempts > 0 && ' · ' + item.attempts + ' 次读取'}
              </p>
              {item.reason && <p className="mt-1 text-xs text-muted-foreground">{item.reason}</p>}
              {item.excerpt && <p className="mt-1 text-xs text-muted-foreground" lang="en">{item.excerpt}</p>}
              {item.products.length > 0 && (
                <details className="mt-2 text-xs">
                  <summary className="cursor-pointer">查看本页商品证据</summary>
                  <ul className="mt-1 list-disc space-y-1 pl-5">
                    {item.products.map((product) => {
                      const sampleId = amazonEvidenceSampleId(item.key, product.asin)
                      const archiveId = amazonArchiveSampleId(product.asin)
                      const color = product.color ?? product.store_variant?.color
                      const size = product.size ?? product.store_variant?.size
                      return (
                        <li key={product.asin} id={sampleId} tabIndex={-1} className="scroll-mt-6 rounded p-1 target:bg-muted">
                          <a href={product.url} target="_blank" rel="noreferrer" className="text-primary">{product.asin} · {product.title_zh ?? product.title}</a>
                          {!isStore && ' · 原排名 ' + (product.rank ?? '未知')}
                          {' · 价 ' + (product.price ?? '未知') + (product.price_currency ? ' ' + product.price_currency : '')}
                          {product.price_label && '（' + product.price_label + '）'}
                          {' · 评分 ' + (product.rating ?? '未知') + ' · 评分数 ' + (product.rating_count ?? '未知')}
                          {(color || size) && ' · ' + [color, size].filter(Boolean).join(' / ')}
                          {product.image_url && <a href={product.image_url} target="_blank" rel="noreferrer" className="ml-2 text-primary">主图</a>}
                          {isStore && snapshot.asin_sources[product.asin] && (
                            <a href={'#' + archiveId} onClick={() => revealAmazonSample(archiveId)} className="ml-2 text-primary">返回归档 {product.asin}</a>
                          )}
                        </li>
                      )
                    })}
                  </ul>
                </details>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
