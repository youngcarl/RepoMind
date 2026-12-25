import { lazy, useEffect, useLayoutEffect, useState, useRef } from 'react'
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  BookMarked,
  BookOpen,
  ChevronRight,
  ChevronsUpDown,
  FileArchive,
  FileDiff,
  FlaskConical,
  FolderGit2,
  GitCompareArrows,
  Inbox,
  KeyRound,
  ListTodo,
  PanelLeft,
  Plus,
  Search,
  Settings2,
  Trophy,
  UserRound,
  X,
} from 'lucide-react'
import {
  ApiContext,
  ApiError,
  createApi,
  useApi,
  type Auth,
  type Session,
  type Task,
  type Repo,
} from './api'
import { Account, Composer, Guide, PickRepo, Review, Upload } from './Dialogs'
import type { ComponentProps } from 'react'
import { HistoricalComposer } from './Revision'
import { IntakeDialog } from './IntakeDialog'
import { TaskView } from './TaskView'
import { TaskContextDialog } from './ContextPreview'
import { LifecycleDialog, recordTask, type TaskAction } from './TaskLifecycle'
import { defaultPair } from './defaultPair'
import { Feature } from './Feature'
import { RepoBrowser, TaskList } from './RepoView'
import { usePinnedRepos, type SnapshotNav } from './Snapshots'
import { Busy, Dialog, Mark, Problem, Status, isWorking, roleName, titleOf } from './ui'
import { QuotaBadge, QuotaPanel, hasQuota } from './Quota'

const InboxView = lazy(() => import('./InboxView').then((m) => ({ default: m.InboxView })))
const InsightsView = lazy(() => import('./InsightsView').then((m) => ({ default: m.InsightsView })))
const CompareView = lazy(() => import('./CompareView').then((m) => ({ default: m.CompareView })))
const DecisionLab = lazy(() => import('./DecisionLab').then((m) => ({ default: m.DecisionLab })))

const ModelPanel = lazy(() => import('./ModelSettings'))

function ModelDialog({ close }: { close: () => void }) {
  const [writing, setWriting] = useState(false)
  return (
    <Dialog title="模型设置" close={close} busy={writing}>
      <Feature>
        <ModelPanel close={close} setWriting={setWriting} />
      </Feature>
    </Dialog>
  )
}

const SearchBox = lazy(() => import('./SearchBox').then((m) => ({ default: m.SearchBox })))
function SearchDialog(props: ComponentProps<typeof SearchBox>) {
  const [slot, setSlot] = useState<HTMLDivElement | null>(null)
  return (
    <Dialog
      title="搜索代码"
      close={props.close}
      large
      tools={<div className="search-slot" ref={setSlot} />}
    >
      {slot && (
        <Feature>
          <SearchBox {...props} slot={slot} />
        </Feature>
      )}
    </Dialog>
  )
}
function Challenge({ close }: { close: () => void }) {
  const [slot, setSlot] = useState<HTMLDivElement | null>(null)
  return (
    <Dialog
      title="评审挑战"
      close={close}
      large
      tools={<div ref={setSlot} className="lab-score" aria-live="polite" />}
    >
      <Feature>
        <DecisionLab slot={slot} />
      </Feature>
    </Dialog>
  )
}
function Login({ login, invalid }: { login: (key: string) => void; invalid: boolean }) {
  const [key, setKey] = useState('')
  return (
    <main className="center-page">
      <form
        className="panel login"
        onSubmit={(e) => {
          e.preventDefault()
          if (key.trim()) login(key.trim())
        }}
      >
        <Mark />
        <h1>登录工作区</h1>
        <label className="field">
          访问密钥
          <input
            type="password"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            autoComplete="off"
            required
            autoFocus
          />
        </label>
        <p className="hint">仅在当前页面内存中使用，刷新后需重新登录。</p>
        {invalid && (
          <p className="warning" role="alert">
            密钥无效或已过期，请重新输入。
          </p>
        )}
        <button className="btn primary" disabled={!key.trim()}>
          <KeyRound size={15} />
          登录
        </button>
      </form>
    </main>
  )
}

type SessionChange = (auth: Auth, review?: boolean) => void
type Modal =
  | { action: TaskAction; id: string }
  | 'repos'
  | 'upload'
  | 'search'
  | 'intake'
  | 'compose'
  | 'models'
  | 'configure-task'
  | 'context'
  | 'quota'
  | 'account'
  | 'switch'
  | 'review'
  | 'guide'
  | 'challenge'
  | null
type Page = 'task' | 'tasks' | 'files' | 'compare' | 'insights' | 'inbox'
type Route = {
  repo: string
  page: Page
  task?: string
  tab?: string
  kind?: string
  thread?: string
  base?: string
  head?: string
  filter?: string
  days?: string
  mode?: string
  scope?: string
  lineage?: string
  path?: string
  start?: string
  end?: string
}
function useRoute() {
  const [hash, setHash] = useState(window.location.hash)
  const [menu, setMenu] = useState(false)
  const [collapsed, setCollapsed] = useState(false)
  useEffect(() => {
    let previous = new URLSearchParams(window.location.hash.slice(1))
    function update() {
      const next = new URLSearchParams(window.location.hash.slice(1))
      const sameComparison =
        next.get('page') === 'compare' &&
        ['page', 'base', 'head'].every((key) => next.get(key) === previous.get(key))
      previous = next
      setHash(window.location.hash)
      setMenu(false)
      if (!sameComparison) window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  const params = new URLSearchParams(hash.slice(1))
  return {
    params,
    menu,
    setMenu,
    collapsed,
    setCollapsed,
    navigate: (route: Route) => {
      setMenu(false)
      window.location.hash = new URLSearchParams(route).toString()
    },
  }
}

type WorkProps = { session: Session; change: SessionChange; reviewAfterSwap: boolean }
function Workspace({ session, change, reviewAfterSwap }: WorkProps) {
  const api = useApi()
  const client = useQueryClient()
  const { params, navigate, menu, setMenu, collapsed, setCollapsed } = useRoute()
  const [modal, setModal] = useState<Modal>(reviewAfterSwap ? 'review' : null)
  const menuClose = useRef<HTMLButtonElement>(null)
  const menuOpen = useRef<HTMLButtonElement>(null)
  // Return to the drawer trigger before a new dialog takes modal focus.
  useLayoutEffect(() => {
    if (!menu) return
    const media = window.matchMedia('(max-width: 900px)')
    const resize = () => {
      if (!media.matches) setMenu(false)
    }
    media.addEventListener('change', resize)
    menuClose.current?.focus()
    return () => {
      media.removeEventListener('change', resize)
      menuOpen.current?.focus()
    }
  }, [menu, setMenu])
  const repos = useQuery({ queryKey: ['repos'], queryFn: ({ signal }) => api.repos(signal) })
  const inbox = params.get('page') === 'inbox'
  const tasks = useQuery({
    queryKey: ['tasks'],
    // Inbox loads only role-scoped metadata; never warm the patch list here.
    enabled: !inbox,
    queryFn: async ({ signal }) => {
      const result = await api.tasks(signal)
      // A successor is immutable. A lagging list replica cannot remove a
      // revision link already returned by the mutation or task detail.
      const prior = new Map(client.getQueryData<Task[]>(['tasks'])?.map((t) => [t.id, t.revision_id]))
      return result.map((t) => {
        const known =
          prior.get(t.id) ?? client.getQueryData<Task>(['task', t.repo_id, t.id])?.revision_id
        return known && !t.revision_id ? { ...t, revision_id: known } : t
      })
    },
    refetchInterval: inbox ? false : (query) => (query.state.data?.some(isWorking) ? 15000 : 60000),
  })
  const comparing = params.get('page') === 'compare'
  const observing = params.get('page') === 'insights'
  const repoId = comparing ? params.get('base') || params.get('repo') : params.get('repo')
  const pinned = usePinnedRepos(repos.data, [repoId, comparing ? params.get('head') : null])
  const available = pinned.available
  const newestId = tasks.data?.[0]?.repo_id
  const repo =
    available.find((r) => r.id === (repoId || newestId)) ?? (repoId ? undefined : available[0])
  const list = tasks.data?.filter((task) => task.repo_id === repo?.id) ?? []
  const taskId = comparing || observing || inbox ? null : params.get('task')
  const listed = taskId ? list.find((t) => t.id === taskId) : list[0]
  // The list is capped at the latest 100 tasks. Resolve pinned older links by ID.
  // Poll only the selected active task, not a whole workspace of patch bodies.
  const detail = useQuery({
    queryKey: ['task', repo?.id, taskId],
    queryFn: ({ signal }) => api.task(taskId!, signal),
    enabled:
      !!taskId &&
      !!repo &&
      (tasks.isSuccess || tasks.isError) &&
      (!listed || isWorking(listed) || listed.status === 'pending_review'),
    initialData: listed,
    staleTime: 2000,
    refetchInterval: (query) => {
      const current = query.state.data
      if (!current) return false
      return isWorking(current) ? 2500 : current.status === 'pending_review' ? 20000 : false
    },
  })
  const current =
    detail.data?.repo_id === repo?.id && detail.data?.id === taskId ? detail.data : undefined
  const task =
    current &&
    (!listed ||
      (current.revision_id && !listed.revision_id) ||
      (current.updated_at > listed.updated_at && (!listed.revision_id || current.revision_id)) ||
      (current.retry_id && !listed.retry_id && current.updated_at === listed.updated_at))
      ? current
      : listed
  useEffect(() => {
    if (
      !current ||
      !listed ||
      current.updated_at <= listed.updated_at ||
      (listed.revision_id && !current.revision_id)
    )
      return
    client.setQueryData<Task[]>(['tasks'], (old = []) =>
      old.map((t) => (t.id === current.id && t.updated_at < current.updated_at ? current : t)),
    )
  }, [current, listed, client])
  const page: Page = inbox
    ? 'inbox'
    : observing
      ? 'insights'
      : comparing
        ? 'compare'
        : params.get('page') === 'files'
          ? 'files'
          : params.get('page') === 'tasks' || !task
            ? 'tasks'
            : 'task'
  const canCreate = session.role === 'developer'
  const configureModels = canCreate && session.local_models === true
  const reviewTarget = useRef<string | undefined>(undefined)
  useEffect(() => {
    if (modal !== 'review') {
      reviewTarget.current = undefined
      return
    }
    if (
      reviewTarget.current &&
      (reviewTarget.current !== task?.id || page !== 'task' || task.status !== 'pending_review')
    ) {
      setModal(null)
    } else if (task) reviewTarget.current = task.id
  }, [modal, page, task])
  const closingRoute = useRef<string | null>(null)
  const close = () => {
    closingRoute.current = window.location.hash
    setModal(null)
  }
  useLayoutEffect(() => {
    // A breakpoint change can hide the dialog's original trigger. Only
    // recover lost focus on dismissal, never override navigation or a new owner.
    const previous = closingRoute.current
    closingRoute.current = null
    if (
      !modal &&
      !menu &&
      previous === window.location.hash &&
      document.activeElement === document.body &&
      !document.querySelector('dialog[open]')
    ) {
      menuOpen.current?.focus({ preventScroll: true })
    }
  }, [modal, menu])
  const open = (next: Modal) => {
    setMenu(false)
    setModal(next)
  }
  const rememberRepo = (next: Repo) => {
    client.setQueryData<Repo[]>(['repos'], (old = []) => [next, ...old.filter((r) => r.id !== next.id)])
    void client.invalidateQueries({ queryKey: ['repos'] })
  }
  const switchRepo = (r: Repo) => {
    close()
    if (inbox) {
      navigate({ page: 'inbox', repo: r.id, scope: 'repository', kind: params.get('kind') || 'all' })
    } else if (observing) {
      navigate({
        page: 'insights',
        repo: r.id,
        scope: 'repository',
        days: params.get('days') || '7',
        mode: params.get('mode') || (session.demo ? 'demo' : 'remote'),
      })
    } else navigate({ repo: r.id, page: 'task' })
  }
  const openTask = (id: string) => {
    close()
    navigate({ repo: repo!.id, page: 'task', task: id })
  }
  const showFiles = (path: string, start = 0, end = 0) => {
    close()
    navigate({ repo: repo!.id, page: 'files', path, start: String(start), end: String(end) })
  }
  const ready = (next: Task) => {
    recordTask(client, next)
    close()
    navigate({ repo: next.repo_id, page: 'task', task: next.id })
  }
  const snapshots: SnapshotNav = {
    compare: ({ base_id: base, head_id: head }) => navigate({ page: 'compare', repo: base, base, head }),
    task: (edge) => navigate({ page: 'task', repo: edge.base_id, task: edge.task_id }),
    browse: (id) => navigate({ page: 'files', repo: id }),
    created: ready,
  }
  const lifecycle = modal && typeof modal === 'object' ? modal : null
  const inspectContext =
    modal === 'context' && page === 'task' && task?.mode === 'remote' && !!task.context_digest
  useEffect(() => {
    if (modal === 'context' && !inspectContext) setModal(null)
  }, [modal, inspectContext])
  useEffect(() => {
    if (lifecycle && (page !== 'task' || task?.id !== lifecycle.id)) setModal(null)
  }, [lifecycle, page, task?.id])
  useEffect(() => {
    if (modal) return
    function onKey(event: KeyboardEvent) {
      if (document.querySelector('dialog[open]')) return
      if (event.key === 'Escape') setMenu(false)
      if (repo && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        setMenu(false)
        setModal('search')
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [repo, modal, setMenu])
  useEffect(() => {
    // Never freeze a default list URL while its task request is still in flight.
    if (
      !tasks.isSuccess ||
      !repos.isSuccess ||
      page === 'compare' ||
      page === 'insights' ||
      page === 'inbox'
    )
      return
    if (repo && (!repoId || repoId !== repo.id || (!taskId && page === 'task' && task))) {
      const state: Route = { repo: repo.id, page }
      if (page === 'task' && task) state.task = task.id
      const hash = '#' + new URLSearchParams(state).toString()
      window.history.replaceState(null, '', hash)
      window.dispatchEvent(new Event('hashchange'))
    }
  }, [repoId, repo, page, task, taskId, repos.isSuccess, tasks.isSuccess])
  useEffect(() => {
    document.title =
      (page === 'inbox'
        ? '评审收件箱'
        : page === 'insights'
          ? '运行观测'
          : page === 'compare'
            ? '快照对比'
            : page === 'task' && task
              ? titleOf(task).slice(0, 60)
              : repo?.name || '工作台') + ' · RepoMind'
  }, [page, task, repo])
  if (repos.isPending || (!inbox && tasks.isPending) || pinned.pending)
    return (
      <main className="center-page">
        <Busy label="正在打开工作台" />
      </main>
    )
  const error = repos.error || (!inbox && (tasks.error || detail.error)) || pinned.error
  const retry = () => {
    pinned.retry()
    void repos.refetch()
    if (!inbox) void tasks.refetch()
    if (taskId && repo) void detail.refetch()
  }
  return (
    <div className={'shell' + (menu ? ' menu-open' : '') + (collapsed ? ' collapsed' : '')}>
      {menu && <button className="scrim" onClick={() => setMenu(false)} aria-label="收起菜单" />}
      <aside className="sidebar" aria-label="工作区">
        <header>
          <Mark />
          <button
            ref={menuClose}
            className="icon-btn mobile-only"
            aria-label="关闭菜单"
            onClick={() => setMenu(false)}
          >
            <X size={17} />
          </button>
        </header>
        <button
          className="repo-picker"
          onClick={() => open('repos')}
          aria-label="切换仓库"
          title={repo?.name}
        >
          <span className="repo-icon">
            <BookMarked size={16} />
          </span>
          <span className="ellipsis">{repo?.name || '选择仓库'}</span>
          <ChevronsUpDown size={15} />
        </button>
        {canCreate && (
          <button className="btn primary create" onClick={() => open(repo ? 'compose' : 'upload')}>
            <Plus size={17} />
            {repo ? '新建任务' : '导入仓库'}
          </button>
        )}
        <nav className="main-nav" aria-label="主导航">
          {configureModels && (
            <button
              className="model-entry"
              type="button"
              aria-label="模型设置"
              aria-describedby="model-entry-state"
              aria-haspopup="dialog"
              title={session.remote_enabled ? '当前模型：' + session.model : '连接模型，启用远程 Agent'}
              onClick={() => open('models')}
            >
              <Settings2 size={17} />
              模型设置
              <span id="model-entry-state" data-enabled={session.remote_enabled}>
                {session.remote_enabled ? '已启用' : '未启用'}
              </span>
            </button>
          )}
          {canCreate && repo && (
            <button onClick={() => open('intake')}>
              <FileDiff size={17} />
              导入补丁
            </button>
          )}
          <button
            aria-current={repo && (page === 'task' || page === 'tasks') ? 'page' : undefined}
            disabled={!repo}
            onClick={() => navigate({ repo: repo!.id, page: 'tasks' })}
          >
            <ListTodo size={17} />
            任务列表{list.length > 0 && <span>{list.length}</span>}
          </button>
          <button
            aria-current={inbox ? 'page' : undefined}
            onClick={() => navigate({ page: 'inbox', repo: repo?.id || '' })}
          >
            <Inbox size={17} />
            评审收件箱
          </button>
          <button
            aria-current={page === 'files' ? 'page' : undefined}
            disabled={!repo}
            onClick={() => navigate({ repo: repo!.id, page: 'files' })}
          >
            <FolderGit2 size={17} />
            仓库浏览
          </button>
          <button
            aria-current={comparing ? 'page' : undefined}
            onClick={() => {
              const pair = defaultPair(available, repo)
              navigate({ repo: pair.base, page: 'compare', ...pair })
            }}
          >
            <GitCompareArrows size={17} />
            快照对比
          </button>
          <button
            aria-current={observing ? 'page' : undefined}
            onClick={() => navigate({ page: 'insights', repo: repo?.id || '' })}
          >
            <Activity size={17} />
            运行观测
          </button>
          <button disabled={!repo} onClick={() => open('search')}>
            <Search size={17} />
            搜索代码<kbd>Ctrl K</kbd>
          </button>
        </nav>
        <div className="recent">
          <h3>最近任务</h3>
          {list.slice(0, 10).map((t) => (
            <button
              key={t.id}
              title={t.prompt}
              aria-current={page === 'task' && task?.id === t.id ? 'page' : undefined}
              onClick={() => openTask(t.id)}
            >
              <Status small status={t.status} />
              <span className="ellipsis">{titleOf(t)}</span>
            </button>
          ))}
          {!list.length && <small>{inbox && !tasks.data ? '打开任务列表后加载' : '暂无任务'}</small>}
        </div>
        <div className="bottom-nav">
          {canCreate && repo && (
            <button onClick={() => open('upload')}>
              <FileArchive size={16} />
              导入仓库
            </button>
          )}
          <button onClick={() => open('guide')}>
            <BookOpen size={16} />
            使用指南
          </button>
        </div>
        <button className="profile" title="当前身份" onClick={() => open('account')}>
          <span className="avatar">
            <UserRound size={17} />
          </span>
          <span className="select-text">
            <strong className="ellipsis">{session.actor}</strong>
            <small>
              {roleName[session.role]}
              {session.demo ? ' · 切换身份' : ''}
            </small>
          </span>
          <ChevronsUpDown size={15} />
        </button>
      </aside>
      <div className="workspace" inert={menu}>
        <header className="topbar">
          <button
            ref={menuOpen}
            aria-label="切换侧栏"
            className="icon-btn"
            onClick={() => {
              if (window.matchMedia('(max-width: 900px)').matches) setMenu(!menu)
              else setCollapsed(!collapsed)
            }}
          >
            <PanelLeft size={17} />
          </button>
          <span className="divider" />
          <nav aria-label="面包屑">
            <button className="crumb-repo ellipsis" onClick={() => open('repos')}>
              {repo?.name || session.workspace}
            </button>
            <ChevronRight size={14} />
            {page === 'task' && task ? (
              <>
                <button onClick={() => navigate({ repo: repo!.id, page: 'tasks' })}>任务列表</button>
                <ChevronRight size={14} />
                <code title={task.id}>#{task.id.slice(0, 8)}</code>
              </>
            ) : (
              <span>
                {inbox
                  ? '评审收件箱'
                  : observing
                    ? '运行观测'
                    : comparing
                      ? '快照对比'
                      : page === 'files'
                        ? '仓库浏览'
                        : '任务列表'}
              </span>
            )}
          </nav>
          {hasQuota(session) && (
            <QuotaBadge
              session={session}
              task={page === 'task' ? task : undefined}
              running={!!tasks.data?.some((t) => t.mode === 'remote' && isWorking(t))}
              open={() => open('quota')}
              expanded={modal === 'quota'}
            />
          )}
          {session.demo && (
            <div className="demo-actions">
              <button
                className="challenge-entry"
                onClick={() => open('challenge')}
                aria-haspopup="dialog"
              >
                <Trophy size={14} />
                评审挑战
              </button>
              <button className="environment" onClick={() => open('guide')}>
                <FlaskConical size={13} />
                {configureModels ? '本机空间' : '演示空间'}
              </button>
            </div>
          )}
        </header>
        <main className="content">
          {error && <Problem error={error} retry={retry} />}
          {inbox ? (
            <Feature key="InboxView">
              <InboxView
                session={session}
                repo={repo}
                params={params}
                account={() => open('account')}
                change={(next) => navigate({ page: 'inbox', repo: repo?.id || '', ...next })}
                visit={({ repo_id, task_id, thread_id }) => {
                  // Always resolve the selected task and historical snapshot by ID.
                  navigate({
                    page: 'task',
                    repo: repo_id,
                    task: task_id,
                    ...(thread_id && { thread: thread_id, tab: 'diff' }),
                  })
                }}
              />
            </Feature>
          ) : observing ? (
            <Feature key="InsightsView">
              <InsightsView
                repos={available}
                repo={repo}
                demo={session.demo}
                params={params}
                change={(next) => navigate({ page: 'insights', repo: repo?.id || '', ...next })}
                openTask={(repoId, id) => navigate({ repo: repoId, page: 'task', task: id })}
              />
            </Feature>
          ) : comparing ? (
            <Feature key="CompareView">
              <CompareView
                repos={available}
                params={params}
                session={session}
                upload={() => open('upload')}
                rememberRepo={rememberRepo}
                navigate={(state) => navigate({ repo: state.base, page: 'compare', ...state })}
                openSource={(id, path) => navigate({ repo: id, page: 'files', path })}
              />
            </Feature>
          ) : repo && taskId && !listed && detail.isPending ? (
            <Busy />
          ) : repo ? (
            page === 'task' && task ? (
              <TaskView
                task={task}
                repo={repo}
                key={task.id}
                tab={params.get('tab') || ''}
                threadId={params.get('thread') || params.get('thread_id') || undefined}
                switchTab={(tab) => navigate({ repo: repo.id, page, task: task.id, tab })}
                openSource={(ref) => showFiles(ref.path, ref.start, ref.end)}
                review={() => open(canCreate ? 'switch' : 'review')}
                inspectContext={() => open('context')}
                session={session}
                repos={available}
                snapshots={snapshots}
                openTask={openTask}
                act={(action) => open({ action, id: task.id })}
              />
            ) : page === 'files' ? (
              <RepoBrowser
                key={repo.id}
                repo={repo}
                path={params.get('path') ?? repo.files[0]?.path ?? ''}
                start={Number(params.get('start'))}
                end={Number(params.get('end'))}
                impact={params.get('tab') === 'impact'}
                snapshots={snapshots}
                showLineage={params.get('lineage') === '1'}
                toggleLineage={() => {
                  const next = new URLSearchParams(params)
                  if (next.get('lineage') === '1') next.delete('lineage')
                  else next.set('lineage', '1')
                  navigate({ ...Object.fromEntries(next), repo: repo.id, page: 'files' })
                }}
                openPath={(path, impact) =>
                  impact
                    ? navigate({ repo: repo.id, page: 'files', path, tab: 'impact' })
                    : showFiles(path)
                }
                search={() => open('search')}
              />
            ) : (
              <TaskList tasks={list} openTask={openTask} />
            )
          ) : (
            !error && (
              <section className="empty">
                <FolderGit2 size={32} />
                <h1>还没有仓库</h1>
                <p>{canCreate ? '从 ZIP 创建第一份可检索的代码快照。' : '请等待开发者导入代码仓库。'}</p>
              </section>
            )
          )}
        </main>
      </div>
      {(lifecycle?.action === 'revise' || lifecycle?.action === 'rescope') &&
        task?.id === lifecycle.id &&
        repo &&
        page === 'task' && (
          <HistoricalComposer
            action={lifecycle.action}
            key={JSON.stringify([
              lifecycle.action,
              session.workspace,
              session.actor,
              repo.id,
              repo.revision,
              task.id,
              task.rejection_digest,
              task.context_digest,
            ])}
            task={task}
            repo={repo}
            session={session}
            close={close}
            done={
              lifecycle.action === 'rescope'
                ? ready
                : (next) => {
                    recordTask(client, next, task)
                    openTask(next.id)
                  }
            }
            refresh={() => {
              void tasks.refetch()
              void detail.refetch()
            }}
          />
        )}
      {lifecycle &&
        lifecycle.action !== 'revise' &&
        lifecycle.action !== 'rescope' &&
        task?.id === lifecycle.id &&
        page === 'task' && (
          <LifecycleDialog
            key={task.id}
            action={lifecycle.action}
            task={task}
            session={session}
            close={close}
            done={(next) => {
              recordTask(client, next, lifecycle.action === 'retry' ? task : undefined)
              openTask(next.id)
            }}
            refresh={() => {
              void tasks.refetch()
              if (taskId && repo) void detail.refetch()
              void client.invalidateQueries({ queryKey: ['events', task.id] })
            }}
          />
        )}
      {modal === 'repos' && (
        <PickRepo
          repos={available}
          current={repo}
          close={close}
          select={switchRepo}
          upload={canCreate ? () => open('upload') : undefined}
        />
      )}
      {modal === 'upload' && canCreate && (
        <Upload
          close={close}
          done={(next) => {
            rememberRepo(next)
            close()
            if (comparing) {
              const base =
                repo && repo.id !== next.id ? repo.id : available.find((r) => r.id !== next.id)?.id
              navigate(
                base
                  ? { repo: base, page: 'compare', base, head: next.id }
                  : { repo: next.id, page: 'compare', base: next.id },
              )
            } else navigate({ repo: next.id, page: 'files' })
          }}
        />
      )}
      {modal === 'search' && repo && (
        <SearchDialog
          key={repo.id}
          repo={repo}
          close={close}
          open={(ref) => showFiles(ref.path, ref.start, ref.end)}
        />
      )}
      {inspectContext && task && <TaskContextDialog key={task.id} task={task} close={close} />}
      {modal === 'intake' && canCreate && repo && (
        <IntakeDialog
          key={repo.id + ':' + repo.revision}
          repo={repo}
          actor={session.actor}
          close={close}
          done={ready}
        />
      )}
      {configureModels && (modal === 'models' || modal === 'configure-task') && (
        <ModelDialog close={modal === 'configure-task' && repo ? () => open('compose') : close} />
      )}
      {modal === 'compose' && canCreate && repo && (
        <Composer
          configure={configureModels ? () => open('configure-task') : undefined}
          key={repo.id + ':' + repo.revision}
          repo={repo}
          session={session}
          close={close}
          done={ready}
        />
      )}
      {modal === 'quota' && hasQuota(session) && (
        <Dialog title="今日请求额度" close={close}>
          <QuotaPanel session={session} />
        </Dialog>
      )}
      {modal === 'guide' && (
        <Guide session={session} close={close} challenge={() => open('challenge')} />
      )}
      {modal === 'challenge' && session.demo && <Challenge close={close} />}
      {(modal === 'account' || modal === 'switch') && (
        <Account
          session={session}
          close={close}
          logout={() => change({})}
          review={modal === 'switch'}
          swap={() => change(canCreate ? { demoReviewer: true } : {}, modal === 'switch')}
        />
      )}
      {modal === 'review' &&
        page === 'task' &&
        !canCreate &&
        task?.status === 'pending_review' &&
        task.requested_by !== session.actor &&
        repo && (
          <Review repo={repo} key={task.id} close={close} task={task} done={ready} refresh={retry} />
        )}
    </div>
  )
}
function Gate({ auth, change, review }: { auth: Auth; change: SessionChange; review: boolean }) {
  const api = useApi()
  const session = useQuery({
    queryKey: ['session'],
    queryFn: ({ signal }) => api.session(signal),
    staleTime: Infinity,
  })
  if (session.isPending)
    return (
      <main className="center-page">
        <Busy label="正在连接" />
      </main>
    )
  if (session.error) {
    if (session.error instanceof ApiError && session.error.status === 401)
      return <Login invalid={!!auth.key} login={(key) => change({ key })} />
    return (
      <main className="center-page">
        <Problem error={session.error} retry={() => session.refetch()} />
      </main>
    )
  }
  return <Workspace session={session.data} change={change} reviewAfterSwap={review} />
}

function Identity({ auth, change, review }: { auth: Auth; change: SessionChange; review: boolean }) {
  const [client] = useState(
    () => new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 10000 } } }),
  )
  const [api] = useState(() => createApi(auth, () => change({})))
  return (
    <QueryClientProvider client={client}>
      <ApiContext.Provider value={api}>
        <Gate auth={auth} change={change} review={review} />
      </ApiContext.Provider>
    </QueryClientProvider>
  )
}
export function App() {
  const [state, setState] = useState<{ id: number; auth: Auth; review: boolean }>({
    id: 0,
    auth: {},
    review: false,
  })
  // Replace the entire query cache when changing identities. Keys never leave memory.
  return (
    <Identity
      key={state.id}
      auth={state.auth}
      review={state.review}
      change={(auth, review = false) => setState({ id: state.id + 1, auth, review })}
    />
  )
}
