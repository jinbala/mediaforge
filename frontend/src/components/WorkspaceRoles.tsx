'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { api } from '@/lib/api'
import { useAuth, type User } from '@/store/auth'

const route = '/v1/auth/workspace-users'
const labels = { admin: '管理员', operator: '运营', reviewer: '审图' }

export function WorkspaceRoles() {
  const currentId = useAuth((state) => state.user?.user_id)
  const [users, setUsers] = useState<User[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  async function run(action: () => Promise<void>) {
    setBusy(true)
    setMessage('')
    try { await action() }
    catch (error) { setMessage(error instanceof Error ? error.message : '工作区角色操作失败') }
    finally { setBusy(false) }
  }

  return <Card>
    <CardHeader className="space-y-2">
      <CardTitle className="text-lg">工作区角色</CardTitle>
      <CardDescription>运营可生成、补图和交付。审图可定稿和交付。管理员可执行全部操作并管理密钥、设置和任务删除。</CardDescription>
    </CardHeader>
    <CardContent className="space-y-2">
      <Button type="button" variant="outline" disabled={busy} onClick={() => void run(async () => setUsers(await api.get<User[]>(route)))}>读取工作区账号</Button>
      {message && <p role="status" className="break-words text-sm">{message}</p>}
      {users?.map((user) => <form key={`${user.user_id}:${user.role}`} className="flex flex-wrap items-center gap-2 rounded-md border p-2" onSubmit={(event) => {
        event.preventDefault()
        const role = new FormData(event.currentTarget).get('role')
        void run(async () => {
          const saved = await api.put<User>(`${route}/${user.user_id}/role`, { role })
          setUsers((current) => current?.map((item) => item.user_id === saved.user_id ? saved : item) ?? null)
          setMessage(`已保存 ${user.email} 的角色`)
        })
      }}>
        <span className="min-w-0 flex-1 break-all text-sm">{user.display_name || user.email}{user.user_id === currentId ? '（当前账号）' : ''}</span>
        {user.user_id === currentId ? <span className="text-sm">{labels[user.role ?? 'admin']}</span> : <>
          <select aria-label={`${user.email} 的角色`} name="role" className="h-9 rounded-md border bg-background px-2 text-sm" defaultValue={user.role ?? 'admin'} disabled={busy}>
            {Object.entries(labels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </select>
          <Button type="submit" size="sm" variant="outline" disabled={busy}>保存角色</Button>
        </>}
      </form>)}
    </CardContent>
  </Card>
}
