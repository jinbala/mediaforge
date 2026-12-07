'use client'

import { useEffect, useState, type FormEvent } from 'react'
import Image from 'next/image'
import { useRouter } from 'next/navigation'
import {
  AlertCircle,
  ArrowDownToLine,
  ArrowRight,
  ChevronDown,
  Clock3,
  ExternalLink,
  FileText,
  History,
  ImageOff,
  ListOrdered,
  Loader2,
  PackageSearch,
  Search,
  SlidersHorizontal,
  Store,
} from 'lucide-react'

import { AmazonCategoryFields, AmazonCategoryReport } from '@/components/research/AmazonCategoryReport'
import { AmazonGalleryReferences } from '@/components/research/AmazonGalleryReferences'
import { AmazonProductCostsFields, AmazonProductReport } from '@/components/research/AmazonProductReport'
import { AmazonAuthorizedReviewFields } from '@/components/research/AmazonAuthorizedReviewFields'
import type { AuthorizedProductReview } from '@/lib/amazon-product'
import { AmazonRunDetails } from '@/components/research/AmazonRunDetails'
import { AmazonResearchWorkspace } from '@/components/research/AmazonResearchWorkspace'
import { AmazonSkills } from '@/components/research/AmazonSkills'
import { AmazonMonitor } from '@/components/research/AmazonMonitor'
import { AmazonScriptTools } from '@/components/research/AmazonScriptTools'
import { AmazonCandidates } from '@/components/research/AmazonCandidates'
import { AmazonStoreProductMatrix } from '@/components/research/AmazonStoreProductMatrix'
import { AmazonStoreBenchmarks } from '@/components/research/AmazonStoreBenchmarks'
import { AmazonStoreRevenue } from '@/components/research/AmazonStoreRevenue'
import { AmazonStoreGrowth } from '@/components/research/AmazonStoreGrowth'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { api } from '@/lib/api'
import { readCategoryInputs, type CategoryInputs } from '@/lib/amazon-category'
import { readProductCosts } from '@/lib/amazon-product'
import type { AmazonResearchContext } from '@/lib/amazon-research-common'
import {
  AMAZON_BRIEF_LIMIT,
  AMAZON_BRIEF_PARAM,
  activeAmazonRun,
  amazonArchiveCounts,
  amazonArchiveCoverage,
  amazonArchiveSampleId,
  amazonEvidenceSampleId,
  amazonHistoryKey,
  amazonIdentityLabel,
  amazonListingSources,
  amazonRunLabels,
  amazonTime,
  downloadAmazonFile,
  formatAmazonReport,
  groupAmazonListings,
  readAmazonHistory,
  revealAmazonSample,
  type AmazonListing,
  type AmazonReport,
  type AmazonRetryTarget,
  type AmazonRun,
  type AmazonRunSummary,
  type ResearchImageBrief,
  type ResearchMode,
} from '@/lib/amazon-research'
import { cn } from '@/lib/utils'
import { useAuth } from '@/store/auth'
import type { AmazonImageReferences } from '@/types/job'

const modes = [
  { value: 'product', label: '单品调研', hint: '卖点、排名与评论样本', sourceLabel: 'ASIN 或商品链接', placeholder: '如 B0033SHO4Q', icon: PackageSearch },
  { value: 'bestsellers', label: '类目榜单', hint: '对比榜单商品与页面价格', sourceLabel: 'Best Sellers 榜单链接', placeholder: 'amazon.com/gp/bestsellers/…', icon: ListOrdered },
  { value: 'store', label: '品牌店铺', hint: '自动采集品牌店铺多个栏目', sourceLabel: '品牌店铺或栏目链接', placeholder: 'amazon.com/stores/…', icon: Store },
] as const

const researchPanels = [
  { id: 'research', label: '市场调研', icon: Search },
  { id: 'tools', label: '调研工具', icon: SlidersHorizontal },
  { id: 'monitor', label: '定时监控', icon: Clock3 },
  { id: 'skills', label: '运营技能', icon: FileText },
] as const

type ResearchPanel = typeof researchPanels[number]['id']

// 三种调研结果共用商品缩略图。缺图或 CDN 加载失败时显示占位。
function AmazonThumbnail({ src, size }: { src?: string | null, size: number }) {
  const [failed, setFailed] = useState(false)
  return (
    <span
      className={cn('grid shrink-0 place-items-center overflow-hidden rounded-md border', src && !failed ? 'bg-white' : 'bg-muted')}
      style={{ width: size, height: size }}
    >
      {src && !failed ? (
        <Image
          src={src}
          alt=""
          width={size}
          height={size}
          className="h-full w-full object-contain"
          referrerPolicy="no-referrer"
          unoptimized
          onError={() => setFailed(true)}
        />
      ) : (
        <span className="flex flex-col items-center gap-1 text-[10px] font-normal text-muted-foreground">
          <ImageOff className="h-4 w-4" aria-hidden="true" />
          无主图
        </span>
      )}
    </span>
  )
}

const compactSizes: Record<string, string> = {
  'x-small': 'XS', small: 'S', medium: 'M', large: 'L', 'x-large': 'XL', 'xx-large': 'XXL',
}

function listingSize(item: AmazonListing) {
  const label = item.store_variant?.size ?? ''
  return compactSizes[label.toLowerCase()] ?? label
}

function ListingSources({ asin, run }: { asin: string; run: AmazonRun | null }) {
  if (!run) return null
  const evidence = amazonListingSources(run, asin)
  if (!evidence.length) return null
  return (
    <div className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted-foreground">
      {evidence.map((item) => {
        const id = amazonEvidenceSampleId(item.key, asin)
        return (
          <a key={item.key} className="hover:text-primary" href={'#' + id} onClick={() => revealAmazonSample(id)}>
            来源 · {item.title_zh ?? item.title}
          </a>
        )
      })}
    </div>
  )
}

function StoreIdentity({ asin, run }: { asin: string; run: AmazonRun | null }) {
  const identity = run?.snapshot.product_archive?.identities[asin]
  if (!identity) return null
  return <p className="mt-0.5 text-xs text-muted-foreground">{amazonIdentityLabel(identity)}</p>
}

function StoreSizeGroup({ items, loading, run, onResearch }: {
  items: AmazonListing[]
  loading: boolean
  run: AmazonRun | null
  onResearch: (url: string) => void
}) {
  const first = items[0]
  const variant = first.store_variant
  // 折叠行用组内首张可用主图，展开后每个尺码仍保留自己的商品链接和调研入口。
  const cover = items.find((item) => item.image_url)?.image_url
  const title = variant?.title_zh ?? variant?.title ?? first.title
  const color = variant?.color_zh ?? variant?.color
  const sizes = [...new Set(items.map(listingSize))]
  return (
    <details className="group">
      <summary className="flex cursor-pointer list-none items-center gap-3 rounded-md px-3 py-3 text-left hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
        <AmazonThumbnail key={cover} src={cover} size={80} />
        <span className="min-w-0 flex-1 space-y-1.5 [overflow-wrap:anywhere]">
          <span className="block font-medium">{title}</span>
          {color && <span className="block text-xs text-muted-foreground">配色 · {color}</span>}
          <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <span>尺码</span>
            {sizes.map((size) => <span key={size} className="rounded border px-1.5 py-0.5 font-medium text-foreground">{size}</span>)}
          </span>
        </span>
        <span className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
          <span className="hidden sm:inline">{items.length} 个规格</span>
          <ChevronDown aria-hidden="true" className="size-4 transition-transform group-open:rotate-180" />
        </span>
      </summary>
      <div className="mx-3 mb-3 rounded-md border bg-background/60">
        {variant?.title_zh && <p className="border-b px-3 py-2 text-xs text-muted-foreground" lang="en">{variant.title}</p>}
        <ul className="divide-y" aria-label="尺码规格">
          {items.map((item) => (
            <li key={item.asin} id={amazonArchiveSampleId(item.asin)} tabIndex={-1} className="flex scroll-mt-6 flex-wrap items-center justify-between gap-x-3 gap-y-1 px-3 py-1.5 target:bg-muted">
              <a href={item.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-2 hover:text-primary">
                <span className="font-medium">{listingSize(item)}</span>
                <span className="font-mono text-xs text-muted-foreground">{item.asin}</span>
                <ExternalLink aria-hidden="true" className="size-3" />
              </a>
              <div>
                <StoreIdentity asin={item.asin} run={run} />
                <ListingSources asin={item.asin} run={run} />
              </div>
              <Button variant="ghost" size="sm" disabled={loading} aria-label={'调研 ' + item.asin} onClick={() => onResearch(item.url)}>
                调研<ArrowRight aria-hidden="true" />
              </Button>
            </li>
          ))}
        </ul>
      </div>
    </details>
  )
}

function Listings({ items, groups, ranked, loading, run, onResearch }: {
  items: AmazonListing[]
  groups: AmazonListing[][]
  ranked: boolean
  loading: boolean
  run: AmazonRun | null
  onResearch: (url: string) => void
}) {
  const showStats = ranked || items.some((item) => item.price || item.rating || item.rating_count)
  return (
    <div className="overflow-x-auto">
      <table className={cn('w-full text-left text-sm', showStats && 'min-w-[570px]')}>
        <thead className="border-b text-xs text-muted-foreground">
          <tr>
            {ranked && <th scope="col" className="px-3 py-2 font-medium">排名</th>}
            <th scope="col" className="px-3 py-2 font-medium">商品</th>
            {showStats && (
              <>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">页面价格</th>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">评分</th>
                <th scope="col" className="whitespace-nowrap px-3 py-2 font-medium">评分数</th>
              </>
            )}
            <th scope="col" className="sr-only">调研操作</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border/70">
          {groups.map(([item, ...rest]) => rest.length ? (
            <tr key={item.asin}>
              <td colSpan={2 + Number(ranked) + (showStats ? 3 : 0)} className="p-0">
                <StoreSizeGroup items={[item, ...rest]} loading={loading} run={run} onResearch={onResearch} />
              </td>
            </tr>
          ) : (
            <tr key={item.asin} id={amazonArchiveSampleId(item.asin)} tabIndex={-1} className="scroll-mt-6 target:bg-muted">
              {ranked && <td className="px-3 py-3 tabular-nums">{item.rank ?? '—'}</td>}
              <td className="px-3 py-3">
                <a className="group flex items-center gap-3 rounded-md" href={item.url} target="_blank" rel="noreferrer">
                  <AmazonThumbnail key={item.image_url} src={item.image_url} size={80} />
                  <span className="min-w-0 break-words">
                    <span className="font-medium group-hover:text-primary group-hover:underline">{item.title_zh ?? item.title}</span>
                    {item.title_zh && <span className="mt-0.5 block text-xs text-muted-foreground" lang="en">{item.title}</span>}
                    {item.title !== item.asin && <span className="mt-0.5 block font-mono text-xs text-muted-foreground">{item.asin}</span>}
                  </span>
                </a>
                <StoreIdentity asin={item.asin} run={run} />
                <ListingSources asin={item.asin} run={run} />
              </td>
              {showStats && (
                <>
                  <td className="whitespace-nowrap px-3 py-3 tabular-nums">{item.price ?? '—'}</td>
                  <td className="px-3 py-3 tabular-nums">{item.rating ?? '—'}</td>
                  <td className="px-3 py-3 tabular-nums">{item.rating_count ?? '—'}</td>
                </>
              )}
              <td className="w-px px-3 py-3">
                <Button variant="ghost" size="sm" disabled={loading} aria-label={'调研 ' + item.asin} onClick={() => onResearch(item.url)}>
                  调研<ArrowRight aria-hidden="true" />
                </Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function ResearchPage() {
  const router = useRouter()
  const user = useAuth((state) => state.user)
  const historyKey = user ? amazonHistoryKey(user.tenant_id, user.user_id) : null
  const [panel, setPanel] = useState<ResearchPanel>('research')
  const [mode, setMode] = useState<ResearchMode>('product')
  const [source, setSource] = useState('')
  const [keyword, setKeyword] = useState('')
  const [reviewSamples, setReviewSamples] = useState('')
  const [authorizedReviews, setAuthorizedReviews] = useState<AuthorizedProductReview[]>([])
  const [legacyReport, setLegacyReport] = useState<AmazonReport | null>(null)
  const [run, setRun] = useState<AmazonRun | null>(null)
  const [targetSku, setTargetSku] = useState('')
  const [handoffs, setHandoffs] = useState<ResearchImageBrief[]>([])
  const [handoffBusy, setHandoffBusy] = useState(false)
  const [handoffOffset, setHandoffOffset] = useState(0)
  const report = run ? run.report : legacyReport
  const [brief, setBrief] = useState('')
  const [gallerySelection, setGallerySelection] = useState<{ reportKey: string; references: AmazonImageReferences } | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [historyOpen, setHistoryOpen] = useState(false)
  const [history, setHistory] = useState<AmazonReport[]>([])
  const [serverHistory, setServerHistory] = useState<AmazonRunSummary[]>([])
  const [historyBusy, setHistoryBusy] = useState(false)
  const [hasOlder, setHasOlder] = useState(false)
  const [historyCursor, setHistoryCursor] = useState<{ created_at: string; id: string } | null>(null)
  const [historyError, setHistoryError] = useState('')
  const activeMode = modes.find((item) => item.value === mode) ?? modes[0]

  const runningId = run && activeAmazonRun(run) ? run.id : null

  useEffect(() => {
    if (!runningId) return
    const controller = new AbortController()
    let timer: number
    async function poll() {
      try {
        const updated = await api.get<AmazonRun>('/v1/research/amazon/runs/' + runningId, { signal: controller.signal })
        if (controller.signal.aborted) return
        setRun((current) => current?.id === updated.id ? updated : current)
        setPollError('')
        if (activeAmazonRun(updated)) timer = window.setTimeout(poll, 1800)
      } catch {
        if (!controller.signal.aborted) {
          setPollError('暂时无法刷新进度，正在重连。也可从历史记录打开任务。')
          timer = window.setTimeout(poll, 5000)
        }
      }
    }
    timer = window.setTimeout(poll, 1200)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [runningId])

  async function runResearch(nextMode: ResearchMode, nextSource: string, options: {
    samples?: string
    authorizedReviews?: AuthorizedProductReview[]
    category?: CategoryInputs
    productCosts?: ReturnType<typeof readProductCosts>
    context?: AmazonResearchContext
    supplementalNotes?: string
  } = {}) {
    if (loading || !nextSource.trim()) return
    setLoading(true)
    setError('')
    setPollError('')
    const body = { mode: nextMode, source: nextSource.trim(), keyword: keyword.trim(), review_samples: options.samples ?? '' }
    try {
      const result = await api.post<AmazonRun>('/v1/research/amazon/runs', {
        ...body,
        category: nextMode === 'bestsellers' ? options.category : undefined,
        product_costs: nextMode === 'product' ? options.productCosts ?? undefined : undefined,
        authorized_reviews: nextMode === 'product' ? options.authorizedReviews : undefined,
        context: options.context,
        supplemental_notes: options.supplementalNotes,
        submission_id: crypto.randomUUID(),
      })
      setRun(result)
      setLegacyReport(null)
      setBrief(result.report?.product?.image_brief ?? '')
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '调研失败，请稍后重试。')
    } finally {
      setLoading(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    try {
      const form = new FormData(event.currentTarget)
      const category = mode === 'bestsellers' ? readCategoryInputs(form) : undefined
      const productCosts = mode === 'product' ? readProductCosts(form) : undefined
      void runResearch(mode, source, { samples: mode === 'product' ? reviewSamples : '', category, productCosts,
        authorizedReviews,
        supplementalNotes: String(form.get('supplemental-notes') ?? '').trim() })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '请检查类目调研参数。')
    }
  }

  function openRelated(nextMode: ResearchMode, url: string, asin?: string, direction?: string) {
    if (loading) return
    setMode(nextMode)
    setSource(url)
    setReviewSamples('')
    setAuthorizedReviews([])
    const sampleAsin = asin ?? (nextMode === 'product' ? url.match(/\/dp\/([A-Z0-9]{10})(?:[/?#]|$)/i)?.[1]?.toUpperCase() : run?.report?.product?.asin)
    const context = run && run.mode !== nextMode && (nextMode !== 'product' || sampleAsin)
      ? { run_id: run.id, asin: sampleAsin, direction: direction?.slice(0, 240) } : undefined
    return runResearch(nextMode, url, { context })
  }

  async function openCategoryStore(asin: string, direction: string) {
    if (!run || loading) return
    setLoading(true)
    setError('')
    try {
      const { url } = await api.get<{ url: string }>(`/v1/research/amazon/runs/${run.id}/samples/${asin}/store`)
      await openRelated('store', url, asin, direction)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '未能核对该商品的品牌店铺。')
    } finally {
      setLoading(false)
    }
  }

  async function loadServerHistory(cursor?: { created_at: string; id: string }) {
    setHistoryBusy(true)
    setHistoryError('')
    try {
      const params = cursor
        ? '?before=' + encodeURIComponent(cursor.created_at) + '&before_id=' + encodeURIComponent(cursor.id)
        : ''
      const items = await api.get<AmazonRunSummary[]>('/v1/research/amazon/runs' + params)
      setServerHistory((previous) => cursor ? [...previous, ...items] : items)
      setHistoryCursor(items.length ? { created_at: items.at(-1)!.created_at, id: items.at(-1)!.id } : null)
      setHasOlder(items.length === 30)
    } catch {
      setHistoryError('服务器调研历史暂时无法读取。')
    } finally {
      setHistoryBusy(false)
    }
  }

  function toggleHistory(open: boolean) {
    setHistoryOpen(open)
    if (!open || !historyKey) return
    try {
      setHistory(readAmazonHistory(historyKey))
    } catch {
      setHistory([])
    }
    void loadServerHistory()
  }

  function restoreHistory(saved: AmazonReport) {
    // 浏览器旧快照按原格式打开，服务器任务可以在账号的其他设备恢复。
    setRun(null)
    setMode(saved.mode)
    setSource(saved.source_url)
    setKeyword(saved.keyword ?? '')
    setReviewSamples(saved.product?.reviews.filter((review) => review.source === 'manual').map((review) => review.text).join('\n') ?? '')
    setLegacyReport(saved)
    setBrief(saved.product?.image_brief ?? '')
    setError('')
    setPanel('research')
    setHistoryOpen(false)
  }

  async function openRun(id: string) {
    setLoading(true)
    try {
      const saved = await api.get<AmazonRun>('/v1/research/amazon/runs/' + id)
      setRun(saved)
      setLegacyReport(null)
      setMode(saved.mode)
      setSource(saved.source)
      setKeyword(saved.inputs.keyword)
      setReviewSamples(saved.inputs.review_samples ?? '')
      setAuthorizedReviews(saved.inputs.authorized_reviews ?? [])
      setBrief(saved.report?.product?.image_brief ?? '')
      setPollError('')
      setError('')
      setPanel('research')
      setHistoryOpen(false)
    } catch (caught) {
      const message = caught instanceof Error ? caught.message : '无法打开调研任务。'
      setError(message)
      setHistoryError(message)
    } finally {
      setLoading(false)
    }
  }

  async function retryRun(target: AmazonRetryTarget, key?: string) {
    if (!run || loading) return
    setLoading(true)
    setError('')
    try {
      const response = await api.post<AmazonRun>('/v1/research/amazon/runs/' + run.id + '/retry?target=' + target + (key ? '&item_key=' + encodeURIComponent(key) : ''), {})
      setRun(response)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '无法恢复调研。')
    } finally {
      setLoading(false)
    }
  }

  function downloadReport(currentReport: AmazonReport) {
    downloadAmazonFile(
      formatAmazonReport(currentReport, brief, run),
      'amazon-research-' + (currentReport.product?.asin ?? currentReport.mode) + '.md',
    )
  }

  async function openHandoffs(offset = 0) {
    setHandoffBusy(true)
    try {
      setHandoffs(await api.get<ResearchImageBrief[]>(`/v1/research/amazon/image-briefs?offset=${offset}`))
      setHandoffOffset(offset)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '交接记录读取失败')
    } finally {
      setHandoffBusy(false)
    }
  }

  async function sendBrief(value = brief || galleryProduct?.image_brief || '') {
    if (!run || handoffBusy) {
      if (!run) setError('请从服务端调研记录打开报告，再保存图片需求。')
      return
    }
    setHandoffBusy(true)
    try {
      const saved = await api.post<ResearchImageBrief>(`/v1/research/amazon/runs/${run.id}/image-briefs`, {
        brief: value.trim(), image_references: references, target_sku: targetSku,
      })
      router.push('/batch?' + AMAZON_BRIEF_PARAM + '=' + saved.id)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '保存交接失败，请重试。')
    } finally {
      setHandoffBusy(false)
    }
  }

  const product = report?.product
  const productOverview = run?.snapshot.product_depth?.overview
  const galleryProduct = productOverview?.product ?? product
  const galleryKey = run?.id ?? (galleryProduct ? galleryProduct.asin + ':' + report?.collected_at : '')
  // 调研报告切换时只读取当前报告的选图，所有带入按钮共用同一组选图。
  const references = gallerySelection?.reportKey === galleryKey ? gallerySelection.references : {}
  const referenceCount = Object.keys(references).length
  const briefButtonLabel = referenceCount ? `带入需求和 ${referenceCount} 张参考图` : '仅带入文字需求'
  const galleryReferences = galleryProduct && <AmazonGalleryReferences
    key={'gallery-' + galleryKey}
    images={galleryProduct.gallery_image_urls?.length
      ? galleryProduct.gallery_image_urls
      : [...(productOverview?.images.map((image) => image.url) ?? []), galleryProduct.image_url]}
    busy={loading || handoffBusy} references={references}
    onChange={(next) => setGallerySelection({ reportKey: galleryKey, references: next })}
    onCreate={() => sendBrief()}
  />
  const storeUrl = product?.store_url
  const listingGroups = report ? groupAmazonListings(report.listings, report.mode) : []
  const productArchive = run?.snapshot.product_archive

  return (
    <div className="mx-auto max-w-[1440px] space-y-4 sm:space-y-5">
      <header className="flex flex-wrap items-center justify-between gap-x-6 gap-y-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">亚马逊调研</h1>
          <p className="mt-1 text-sm text-muted-foreground">从 Amazon 美国站的公开商品、榜单和店铺发现选品线索。</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Dialog open={historyOpen} onOpenChange={toggleHistory}>
            <DialogTrigger asChild>
              <Button type="button" variant="outline" size="sm" disabled={loading || !historyKey}>
                <History aria-hidden="true" />历史记录
              </Button>
            </DialogTrigger>
            <DialogContent className="w-[calc(100%-2rem)] gap-3 rounded-lg p-4 sm:p-6">
              <DialogHeader>
                <DialogTitle>调研历史记录</DialogTitle>
                <DialogDescription>单品、类目和店铺深调研可在同一账号的其他设备打开。旧单页结果保存在当前浏览器。</DialogDescription>
              </DialogHeader>
              {historyError && <p role="status" className="text-sm text-muted-foreground">{historyError}</p>}
              {historyBusy && <p role="status" className="text-sm text-muted-foreground">正在读取调研任务…</p>}
              {serverHistory.length > 0 && (
                <ul className="max-h-[40vh] min-w-0 divide-y overflow-y-auto rounded-md border">
                  {serverHistory.map((item) => (
                    <li key={item.id}>
                      <button type="button" disabled={loading} className="block w-full break-words px-3 py-2.5 text-left text-sm hover:bg-muted/50" onClick={() => void openRun(item.id)}>
                        {item.title ?? item.source}
                        <span className="mt-1 block text-xs text-muted-foreground">
                          {modes.find((entry) => entry.value === item.mode)?.label} · {amazonRunLabels[item.status]} · {amazonTime(item.created_at)}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {hasOlder && historyCursor && <Button variant="outline" size="sm" disabled={historyBusy} onClick={() => void loadServerHistory(historyCursor)}>加载更早记录</Button>}
              {history.length ? (
                <>
                <p className="text-sm font-medium">本浏览器旧快照</p>
                <ul className="max-h-[55vh] min-w-0 divide-y overflow-y-auto rounded-md border">
                  {history.map((saved) => (
                    <li key={`${saved.mode}:${saved.source_url}`}>
                      <button type="button" className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring" onClick={() => restoreHistory(saved)}>
                        <span className="min-w-0 flex-1">
                          <span className="line-clamp-2 break-words text-sm font-medium">{saved.title_zh ?? saved.title}</span>
                          <span className="mt-1 flex flex-wrap gap-x-2 text-xs text-muted-foreground">
                            <span>{modes.find((item) => item.value === saved.mode)?.label}</span>
                            {saved.product && <span className="font-mono">{saved.product.asin}</span>}
                            <time dateTime={saved.collected_at}>{amazonTime(saved.collected_at)}</time>
                          </span>
                        </span>
                        <ArrowRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground" />
                      </button>
                    </li>
                  ))}
                </ul>
                </>
              ) : !historyError && !historyBusy && !serverHistory.length && (
                <p className="rounded-md border px-3 py-6 text-center text-sm text-muted-foreground">暂无调研记录</p>
              )}
            </DialogContent>
          </Dialog>
          <Button asChild variant="ghost" size="sm">
            <a href="https://www.amazon.com/" target="_blank" rel="noopener noreferrer" aria-label="打开 Amazon 美国站（新标签页）">
              Amazon 美国站 <ExternalLink aria-hidden="true" />
            </a>
          </Button>
        </div>
      </header>
      <details className="rounded-lg border bg-card p-3" onToggle={(event) => {
        if (event.currentTarget.open) void openHandoffs()
      }}>
        <summary className="cursor-pointer text-sm font-medium">图片需求交接记录</summary>
        <ul className="mt-2 space-y-2 text-sm">
          {handoffs.map((item) => (
            <li key={item.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b py-2">
              <span>第 {item.version} 版 · {item.target_sku || 'SKU 待定'} · {new Date(item.created_at).toLocaleString()}</span>
              <Button variant="link" size="sm" className="h-auto p-0" onClick={() => void openRun(item.run_id)}>查看来源调研</Button>
              <Button variant="link" size="sm" className="h-auto p-0" onClick={() => router.push('/batch?' + AMAZON_BRIEF_PARAM + '=' + item.id)}>打开创作</Button>
            </li>
          ))}
          {!handoffs.length && <li className="text-muted-foreground">{handoffBusy ? '正在读取…' : '暂无交接记录'}</li>}
        </ul>
        <div className="mt-2 flex gap-2">
          <Button variant="outline" size="sm" disabled={handoffBusy || handoffOffset === 0} onClick={() => void openHandoffs(handoffOffset - 30)}>上一页</Button>
          <Button variant="outline" size="sm" disabled={handoffBusy || handoffs.length < 30} onClick={() => void openHandoffs(handoffOffset + 30)}>下一页</Button>
        </div>
      </details>

      <nav aria-label="亚马逊调研功能" className="grid grid-cols-2 gap-1.5 rounded-xl border bg-card p-1.5 sm:flex sm:gap-2">
        {researchPanels.map(({ id, label, icon: Icon }) => (
          <Button
            key={id}
            id={`research-nav-${id}`}
            type="button"
            variant="ghost"
            aria-pressed={panel === id}
            aria-controls={`research-panel-${id}`}
            onClick={() => setPanel(id)}
            className={cn(
              'min-w-0 justify-start border border-transparent px-3 sm:px-4',
              panel === id ? 'border-primary/25 bg-primary/10 text-primary hover:bg-primary/15 hover:text-primary' : 'text-muted-foreground',
            )}
          >
            <Icon aria-hidden="true" />{label}
          </Button>
        ))}
      </nav>

      {/* 面板切换只隐藏内容，调研草稿和各工具结果保留在当前页面。 */}
      <section id="research-panel-research" aria-labelledby="research-nav-research" hidden={panel !== 'research'} className="min-w-0 space-y-4 sm:space-y-5">
        {/* 关闭浏览器自动补全，避免历史链接弹层遮住调研内容。 */}
        <form onSubmit={submit} autoComplete="off" className="space-y-4 rounded-xl border bg-card p-3 sm:p-5" aria-busy={loading}
          onInvalidCapture={(event) => {
            // 表单折叠后，展开无效字段所在的区域，浏览器才能定位它。
            let disclosure = (event.target as HTMLElement).closest('details')
            while (disclosure && event.currentTarget.contains(disclosure)) {
              disclosure.open = true
              disclosure = disclosure.parentElement?.closest('details') ?? null
            }
          }}>
          <div className="grid grid-cols-3 gap-1.5 sm:gap-2" role="group" aria-label="调研类型">
            {modes.map(({ value, label, hint, icon: Icon }) => (
              <button
                type="button"
                key={value}
                aria-pressed={mode === value}
                disabled={loading}
                onClick={() => {
                  if (value !== mode) {
                    setMode(value)
                    setSource('')
                    setReviewSamples('')
                    setError('')
                  }
                }}
                className={cn(
                  'flex min-w-0 items-center justify-center gap-1.5 rounded-lg border px-1 py-2.5 text-left transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-70 sm:justify-start sm:gap-3 sm:px-3',
                  mode === value ? 'border-primary/45 bg-primary/10' : 'bg-background/60 hover:bg-muted/50',
                )}
              >
                <Icon aria-hidden="true" className={cn('size-3.5 shrink-0 sm:size-5', mode === value ? 'text-primary' : 'text-muted-foreground')} />
                <span>
                  <span className="block text-xs font-medium sm:text-sm">{label}</span>
                  <span className="mt-0.5 hidden text-xs text-muted-foreground sm:block">{hint}</span>
                </span>
              </button>
            ))}
          </div>

          <div className="grid gap-3 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_auto] lg:items-end">
            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="research-source">{activeMode.sourceLabel}</Label>
              <Input id="research-source" required maxLength={2000} value={source} onChange={(event) => setSource(event.target.value)} placeholder={activeMode.placeholder} disabled={loading} spellCheck={false} />
            </div>
            <div className="min-w-0 space-y-1.5">
              <Label htmlFor="research-keyword">联想关键词 <span className="font-normal text-muted-foreground">（可选）</span></Label>
              <Input id="research-keyword" maxLength={100} value={keyword} onChange={(event) => setKeyword(event.target.value)} placeholder="如 womens linen pants" disabled={loading} />
            </div>
            <Button type="submit" disabled={loading || !source.trim()}>
              {loading ? <Loader2 className="animate-spin" aria-hidden="true" /> : <Search aria-hidden="true" />}
              {loading ? '正在调研' : '开始调研'}
            </Button>
          </div>

          <details className="group/conditions border-t pt-2 text-sm">
            <summary className="flex w-fit cursor-pointer list-none items-center gap-2 rounded-md px-2 py-1.5 font-medium text-muted-foreground hover:bg-muted/40 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden">
              <ChevronDown aria-hidden="true" className="size-4 -rotate-90 transition-transform group-open/conditions:rotate-0" />
              补充调研条件 <span className="text-xs font-normal">（可选）</span>
            </summary>
            <div className="space-y-3 pt-2">
              {mode === 'product' && (
                <>
                  <AmazonProductCostsFields key={run?.mode === 'product' ? run.id : 'new-product'} saved={run?.mode === 'product' ? run.inputs.product_costs : undefined} />
                  <div className="space-y-2 rounded-md border p-3">
                    <Label htmlFor="research-review-samples">评论样本</Label>
                    <Textarea
                      id="research-review-samples"
                      maxLength={4000}
                      value={reviewSamples}
                      onChange={(event) => setReviewSamples(event.target.value)}
                      disabled={loading}
                      placeholder="每行粘贴一条评论片段，支持中英文。"
                    />
                    <AmazonAuthorizedReviewFields value={authorizedReviews} onChange={setAuthorizedReviews} disabled={loading} />
                  </div>
                </>
              )}
              {mode === 'bestsellers' && <AmazonCategoryFields key={run?.mode === 'bestsellers' ? run.id : 'new-category'} saved={run?.mode === 'bestsellers' ? run.inputs.category : undefined} />}
              <div className="space-y-2 rounded-md border p-3">
                <Label htmlFor="research-supplemental-notes">公开或授权资料</Label>
                <Textarea id="research-supplemental-notes" key={run?.id ?? mode} name="supplemental-notes" maxLength={2000}
                  defaultValue={run?.mode === mode ? run.inputs.supplemental_notes : ''}
                  placeholder="说明可引用的资料、来源与采集日期；不要填写凭证或个人信息。补充资料不计入公开样本统计。" />
              </div>
            </div>
          </details>
          <p className="sr-only" role="status">{loading ? '正在读取 Amazon 页面' : report ? '调研报告已就绪' : ''}</p>
        </form>

        {error && (
          <div role="alert" className="flex gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-4 py-3 text-sm text-destructive">
            <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />{error}
          </div>
        )}

        {run && <AmazonRunDetails key={'progress-' + run.id} run={run} busy={loading} pollError={pollError} onRetry={(target, key) => void retryRun(target, key)} />}
        {run && <AmazonResearchWorkspace run={run} busy={loading} onOpen={(id) => void openRun(id)} onRetryTranslation={() => void retryRun('translation')} />}
        <AmazonCandidates key={historyKey ?? 'candidates'} run={run} onOpen={openRun} onHandoff={(sku) => {
          setTargetSku(sku)
          document.getElementById('image-brief')?.focus()
        }} />

        {run?.mode === 'product' && galleryReferences}
        {run?.mode === 'product' && <AmazonProductReport key={'product-' + run.id} run={run}
          onRunChange={(saved) => setRun((current) => current?.id === saved.id && current.attempt === saved.attempt
            && new Date(saved.updated_at) >= new Date(current.updated_at) ? saved : current)}
          onBrief={sendBrief} briefButtonLabel={briefButtonLabel} onStore={(url) => openRelated('store', url)} />}
        {run?.mode === 'bestsellers' && <AmazonCategoryReport run={run} busy={loading} onProduct={(url, asin, direction) => openRelated('product', url, asin, direction)} onStore={(asin, direction) => void openCategoryStore(asin, direction)} />}
        {run?.mode === 'store' && run.snapshot.product_matrix && <AmazonStoreProductMatrix key={'matrix-' + run.id} run={run} matrix={run.snapshot.product_matrix} onOpen={(id) => void openRun(id)} />}
        {run?.snapshot.competition && !activeAmazonRun(run) && <AmazonStoreBenchmarks competition={run.snapshot.competition} />}
        {run?.snapshot.revenue && <AmazonStoreRevenue run={run} revenue={run.snapshot.revenue} />}
        {run?.snapshot.growth && <AmazonStoreGrowth growth={run.snapshot.growth} />}

        {report && (!run || run.mode === 'store') && (
          <article className="space-y-5" aria-label="调研报告">
            <header className="flex flex-wrap items-start justify-between gap-3 border-b pb-4">
              <div className="min-w-0 flex-1 space-y-1">
                <h2 className="break-words text-lg font-semibold">{report.title_zh ?? report.title}</h2>
                {report.title_zh && <p className="break-words text-xs text-muted-foreground" lang="en">{report.title}</p>}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted-foreground">
                  <a href={report.source_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 hover:text-primary">查看 Amazon 来源 <ExternalLink className="h-3 w-3" /></a>
                  <time dateTime={report.collected_at}>{amazonTime(report.collected_at)}</time>
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                {storeUrl && (
                  <Button variant="outline" disabled={loading} onClick={() => openRelated('store', storeUrl)}>
                    <Store aria-hidden="true" />调研品牌店铺
                  </Button>
                )}
                <Button variant="outline" onClick={() => downloadReport(report)}><ArrowDownToLine aria-hidden="true" />下载报告</Button>
              </div>
            </header>

            {report.warnings.length > 0 && (
              <ul className="space-y-1 rounded-lg border border-amber-500/30 bg-amber-500/[0.06] px-4 py-3 text-sm text-muted-foreground">
                {report.warnings.map((warning) => <li key={warning}>{warning}</li>)}
              </ul>
            )}

            {product && (
              <>
                <div className="flex flex-wrap items-start gap-4 rounded-lg border bg-card p-4 sm:flex-nowrap">
                  <a className="rounded-md" href={product.url} target="_blank" rel="noreferrer" aria-label={`在 Amazon 查看商品 ${product.asin}`}>
                    <AmazonThumbnail key={product.image_url} src={product.image_url} size={128} />
                  </a>
                  <dl className="grid min-w-0 flex-1 basis-48 grid-cols-2 gap-x-4 gap-y-3 text-sm md:grid-cols-3">
                    {[
                      ['ASIN', product.asin], ['品牌', product.brand], ['类目', product.category],
                      ['页面价格', product.price], ['评分', product.rating && product.rating + ' / 5'], ['评分数', product.rating_count],
                    ].map(([label, value]) => (
                      <div key={label} className="min-w-0">
                        <dt className="text-xs text-muted-foreground">{label}</dt>
                        <dd className="mt-0.5 break-words font-medium">{value ?? '—'}</dd>
                      </div>
                    ))}
                    {product.sales_ranks.length > 0 && (
                      <div className="col-span-full min-w-0">
                        <dt className="text-xs text-muted-foreground">畅销排名</dt>
                        <dd className="mt-1 flex flex-wrap gap-2">{product.sales_ranks.map((rank) => <Badge variant="outline" key={rank}>{rank}</Badge>)}</dd>
                      </div>
                    )}
                  </dl>
                </div>
                {product.highlights.length > 0 && (
                  <section className="rounded-lg border bg-card p-4">
                    <h3 className="font-medium">商品页卖点</h3>
                    <ul className="mt-2 list-disc space-y-2 pl-5 text-sm text-muted-foreground">
                      {product.highlights.map((item) => <li key={item}>{item}</li>)}
                    </ul>
                  </section>
                )}
                {product.reviews.length > 0 && (
                  <section className="space-y-3 rounded-lg border bg-card p-4">
                    <h3 className="font-medium">评论样本 · {product.reviews.length} 条</h3>
                    {product.review_topics.length > 0 && (
                      <ul className="grid gap-2 sm:grid-cols-2">
                        {product.review_topics.map((topic) => (
                          <li className="rounded-md border p-3" key={topic.label}>
                            <p className="flex flex-wrap gap-x-2 text-sm font-medium">{topic.label}<span className="font-normal text-muted-foreground">{topic.matches} 条提及</span></p>
                            <p className="mt-1 text-xs text-muted-foreground">{topic.suggestion}</p>
                          </li>
                        ))}
                      </ul>
                    )}
                    <details className="text-sm">
                      <summary className="w-fit cursor-pointer font-medium text-muted-foreground hover:text-foreground">查看评论原文片段</summary>
                      <ul className="mt-2 divide-y">
                        {product.reviews.map((review) => (
                          <li key={review.text} className="py-2">
                            <p className="text-xs text-muted-foreground">{review.source === 'manual' ? '手动录入' : '商品公开页'}{review.rating && ' · ' + review.rating + ' 星'}</p>
                            <p className="mt-1 break-words">{review.text}</p>
                          </li>
                        ))}
                      </ul>
                    </details>
                  </section>
                )}
                {galleryReferences}
                <section className="space-y-3 rounded-lg border border-primary/25 bg-card p-4">
                  <Label htmlFor="image-brief" className="text-base font-medium">图片制作需求</Label>
                  <Textarea id="image-brief" className="min-h-32" maxLength={AMAZON_BRIEF_LIMIT} value={brief} onChange={(event) => setBrief(event.target.value)} />
                  <Label htmlFor="brief-target-sku">目标 SKU（选填）</Label>
                  <Input id="brief-target-sku" value={targetSku} maxLength={255} onChange={(event) => setTargetSku(event.target.value)} />
                  <div className="flex flex-wrap items-center gap-3">
                    <Button disabled={loading || handoffBusy || (!brief.trim() && !referenceCount)} onClick={() => void sendBrief()}>{briefButtonLabel} <ArrowRight aria-hidden="true" /></Button>
                    {!referenceCount && <a href="#amazon-image-references" className="text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground">先选择参考图</a>}
                  </div>
                </section>
              </>
            )}

            {(report.listings.length > 0 || productArchive) && (
              <section className="rounded-lg border bg-card">
                <h3 className="px-4 pt-4 font-medium">
                  {productArchive ? '商品归档' : '商品样本 · ' + (listingGroups.length < report.listings.length
                    ? `${listingGroups.length} 组 · ${report.listings.length} 个 ASIN`
                    : `${report.listings.length} 件`)}
                </h3>
                {productArchive && (
                  <div className="space-y-2 px-4 py-3">
                    <dl className="flex flex-wrap gap-x-6 gap-y-2" aria-label="商品归档计数">
                      {amazonArchiveCounts(productArchive).map(([label, count]) => (
                        <div key={label}>
                          <dt className="text-xs text-muted-foreground">{label}</dt>
                          <dd className="text-base font-medium tabular-nums">{count}</dd>
                        </div>
                      ))}
                    </dl>
                    <p className="text-xs text-muted-foreground">{amazonArchiveCoverage(productArchive)}</p>
                  </div>
                )}
                {report.listings.length > 0 && <Listings items={report.listings} groups={listingGroups} ranked={report.mode === 'bestsellers'} loading={loading} run={run} onResearch={(url) => openRelated('product', url)} />}
              </section>
            )}

            {report.store_pages.length > 0 && !run && (
              <section className="rounded-lg border bg-card p-4">
                <h3 className="font-medium">店铺栏目 · {report.store_pages.length} 个</h3>
                <ul className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                  {report.store_pages.map((page) => (
                      <li key={page.url}>
                        <Button className="h-auto min-h-9 w-full justify-between whitespace-normal py-2 text-left" variant="outline" disabled={loading} onClick={() => openRelated('store', page.url)}>
                          <span className="min-w-0 break-words">
                            <span className="block">{page.title_zh ?? page.title}</span>
                            {page.title_zh && <span className="block text-xs font-normal text-muted-foreground" lang="en">{page.title}</span>}
                          </span>
                          <ArrowRight aria-hidden="true" />
                        </Button>
                      </li>
                  ))}
                </ul>
              </section>
            )}

            {report.keyword && (
              <section className="rounded-lg border bg-card p-4">
                <h3 className="font-medium">搜索联想词 · {report.keyword}</h3>
                <p className="mt-1 text-xs text-muted-foreground">来自 Amazon 搜索框，数据仅包含联想词。</p>
                {report.suggestions.length ? (
                  <ul className="mt-3 flex flex-wrap gap-2">{report.suggestions.map((word) => <li key={word}><Badge variant="secondary">{word}</Badge></li>)}</ul>
                ) : <p className="mt-3 text-sm text-muted-foreground">当前无可用结果。</p>}
              </section>
            )}
          </article>
        )}
      </section>

      <section id="research-panel-tools" aria-labelledby="research-nav-tools" hidden={panel !== 'tools'} className="min-w-0 rounded-xl border bg-card p-3 sm:p-5">
        <AmazonScriptTools key={historyKey ?? 'anonymous'} historyKey={historyKey} keyword={keyword} source={mode === 'product' ? source : ''} />
      </section>
      <section id="research-panel-monitor" aria-labelledby="research-nav-monitor" hidden={panel !== 'monitor'} className="min-w-0 rounded-xl border bg-card p-3 sm:p-5">
        <AmazonMonitor key={historyKey ?? 'anonymous'} active={panel === 'monitor'} source={mode === 'product' ? source : ''} />
      </section>
      <section id="research-panel-skills" aria-labelledby="research-nav-skills" hidden={panel !== 'skills'} className="min-w-0 rounded-xl border bg-card p-3 sm:p-5">
        <AmazonSkills key={historyKey ?? 'anonymous'} active={panel === 'skills'} />
      </section>
    </div>
  )
}
