import { useEffect, useState } from 'react'
import Image from 'next/image'
import { ImageIcon } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { recolorPhotoUrl } from '@/lib/recolor-api'

export const recolorSelectClass = 'h-10 w-full rounded-md border border-input bg-background px-3 text-sm disabled:opacity-50'
const PREVIEW_SIZE = 'max-h-52 w-full rounded-md bg-muted object-contain'

export function RecolorError({ message }: { message: string }) {
  return <p role="alert" className="break-words rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{message}</p>
}

export function RecolorPhoto({ url, alt }: { url: string; alt: string }) {
  const [failedUrl, setFailedUrl] = useState('')
  const safe = recolorPhotoUrl(url)
  if (!safe || failedUrl === safe) return <div className="flex min-h-20 items-center justify-center gap-2 rounded-md bg-muted p-2 text-xs text-muted-foreground"><ImageIcon size={16} aria-hidden="true" />图片不可用</div>
  return <a href={safe} target="_blank" rel="noreferrer" aria-label={`${alt}（打开原图）`}>
    <Image unoptimized width={320} height={240} alt={alt} src={safe} onError={() => setFailedUrl(safe)} className={PREVIEW_SIZE} />
  </a>
}

export function RecolorLocalPhoto({ file, alt }: { file: File; alt: string }) {
  const [preview, setPreview] = useState<{ file: File; url: string }>()
  useEffect(() => {
    const url = URL.createObjectURL(file)
    const timer = window.setTimeout(() => setPreview({ file, url }), 0)
    return () => { window.clearTimeout(timer); URL.revokeObjectURL(url) }
  }, [file])
  if (preview?.file !== file) return null
  return <Image unoptimized width={320} height={240} alt={alt} src={preview.url} className={PREVIEW_SIZE} />
}

export function RecolorStatus({ children }: { children: string }) {
  return <Badge variant="outline" className="whitespace-normal">{children}</Badge>
}
