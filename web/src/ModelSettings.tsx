import { useEffect, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, ListFilter, LoaderCircle, PlugZap, ShieldCheck, Trash2 } from 'lucide-react'
import { ApiError, useApi, type LocalProvider, type ModelSettings, type Session } from './api'
import { Busy } from './ui'
import './model-settings.css'

const idPattern = /^(?!sk-)(?!.*:\/\/)[a-z0-9][a-z0-9._:/-]{0,149}$/i
const keyPattern = /^[!-~]{8,512}$/
type Action = 'models' | 'test' | 'enable' | 'clear'
type Props = {
  close: () => void
  setWriting: (writing: boolean) => void
}

function failure(error: unknown) {
  // Don't render arbitrary HTTP bodies, validation echoes or provider errors near a credential.
  if (error instanceof ApiError) {
    if (error.status === 403) return '请从本机工作台以开发者身份打开模型设置。'
    if (error.status === 409) return '模型配置已变化，请重新打开设置。'
    if (error.status === 422) return '请核对模型 ID，切换服务商时需填写对应的新密钥。'
    if (error.status === 502) {
      const status = /^模型服务返回 HTTP (\d{3})$/.exec(error.message)?.[1]
      if (status === '401' || status === '403') return '认证失败，请检查密钥和模型访问权限。'
      if (status === '429') return '请求受限，请检查服务商额度或稍后重试。'
      if (status) return '模型服务返回 HTTP ' + status + '，请核对模型 ID 和访问权限。'
      return '未收到有效响应，请检查服务商连接。请求未自动重试。'
    }
  }
  return '未确认操作结果，请检查本机服务并重新打开设置。'
}

export default function ModelPanel(props: Props) {
  const api = useApi()
  const settings = useQuery({
    queryKey: ['local-model'],
    queryFn: ({ signal }) => api.modelSettings(signal),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
  })
  if (settings.isPending) return <Busy label="正在读取本机设置" />
  if (settings.isError || !settings.data.providers?.some((p) => p.id === settings.data.provider)) {
    return (
      <div className="error" role="alert">
        读取本机模型设置失败。
        <button className="link" onClick={() => void settings.refetch()}>
          重试
        </button>
      </div>
    )
  }
  return <SettingsForm key={settings.data.revision} active={settings.data} {...props} />
}

function SettingsForm({ active, close, setWriting }: Props & { active: ModelSettings }) {
  const api = useApi()
  const client = useQueryClient()
  const [provider, setProvider] = useState(active.provider)
  const [model, setModel] = useState(active.model)
  const [options, setOptions] = useState<string[]>([])
  const [manual, setManual] = useState(true)
  const [keyState, setKeyState] = useState<'empty' | 'valid' | 'invalid'>('empty')
  const [action, setAction] = useState<Action>()
  const [confirm, setConfirm] = useState(false)
  const [notice, setNotice] = useState<{ error?: boolean; text: string }>()
  const keyField = useRef<HTMLInputElement>(null)
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  const service = active.providers.find((p) => p.id === provider)!
  const current = active.providers.find((p) => p.id === active.provider)!
  const reuse = active.enabled && provider === active.provider
  const hasKey = keyState === 'valid' || (keyState === 'empty' && reuse)
  const valid = idPattern.test(model.trim())
  const changed = !reuse || model.trim() !== active.model || keyState !== 'empty'

  function forgetList() {
    setOptions([])
    setManual(true)
    setNotice(undefined)
  }
  async function run(next: Action) {
    if (pending.current) return
    const writing = next === 'clear' || next === 'enable'
    const controller = new AbortController()
    pending.current = controller
    const { signal } = controller
    setAction(next)
    setWriting(writing)
    setNotice(undefined)
    try {
      const revision = active.revision
      let saved: ModelSettings
      if (next === 'clear') {
        saved = await api.clearModel(revision, signal)
      } else {
        // Read the uncontrolled password only for a direct user action. Do not put
        // its value in React state, query keys, links, feedback or browser storage.
        const secret = keyField.current!.value.trim()
        if (secret ? !keyPattern.test(secret) : !reuse) return
        const access = { provider, revision, ...(secret ? { api_key: secret } : {}) }
        if (next === 'models') {
          const result = await api.listModels(access, signal)
          if (signal.aborted) return
          const list = [
            ...new Set(
              result.models.filter(
                (id) => typeof id === 'string' && idPattern.test(id) && !(secret && id.includes(secret)),
              ),
            ),
          ]
          setOptions(list)
          setManual(!list.length || (!!model.trim() && !list.includes(model.trim())))
          setNotice({
            text: list.length
              ? '已获取 ' + list.length + ' 个模型。'
              : '未找到可选模型，请手动填写模型 ID。',
          })
          return
        }
        const input = { ...access, model: model.trim() }
        if (!idPattern.test(input.model)) return
        if (secret && input.model.includes(secret)) {
          setNotice({ error: true, text: '请检查模型 ID，避免误填密钥。' })
          return
        }
        if (next === 'test') {
          const result = await api.testModel(input, signal)
          if (!signal.aborted && result.ok === true)
            setNotice({ text: '测试通过，模型已响应。' + (changed ? '启用后才能用于任务。' : '') })
          else if (!signal.aborted) setNotice({ error: true, text: '未确认模型响应。' })
          return
        }
        saved = await api.enableModel(input, signal)
      }
      if (signal.aborted) return
      keyField.current!.value = ''
      // Reflect the acknowledged write immediately; re-read the session from the local service.
      client.setQueryData<Session>(
        ['session'],
        (session) =>
          session && {
            ...session,
            remote_enabled: saved.enabled,
            model: saved.enabled ? saved.model : null,
          },
      )
      client.setQueryData(['local-model'], saved)
      void client.invalidateQueries({ queryKey: ['session'] })
      close()
    } catch (error) {
      if (!signal.aborted) setNotice({ error: true, text: failure(error) })
    } finally {
      if (!signal.aborted) {
        pending.current = null
        setAction(undefined)
        setWriting(false)
      }
    }
  }
  const feedback = notice && (
    <p className={notice.error ? 'error' : 'model-feedback'} role={notice.error ? 'alert' : 'status'}>
      {!notice.error && <CheckCircle2 size={15} />}
      {notice.text}
    </p>
  )
  return (
    <div className="model-settings">
      <section aria-label="当前配置" className="model-summary">
        <ShieldCheck size={21} />
        <div>
          <strong>
            {active.enabled ? '已启用 · ' + current.label + ' / ' + active.model : '仅本次会话有效'}
          </strong>
          <p>密钥仅保存在本机服务内存中，服务退出即清除。任务外发仍需逐次确认。</p>
        </div>
      </section>
      <fieldset disabled={!!action || confirm} hidden={confirm}>
        <div className="field">
          <label htmlFor="model-provider">服务商</label>
          <select
            id="model-provider"
            value={provider}
            aria-describedby="model-address"
            onChange={(e) => {
              setProvider(e.target.value as LocalProvider)
              keyField.current!.value = ''
              setKeyState('empty')
              setModel('')
              forgetList()
            }}
          >
            {active.providers.map((p) => (
              <option value={p.id} key={p.id}>
                {p.label}
              </option>
            ))}
          </select>
          <small id="model-address">{service.base_url}</small>
        </div>
        <div className="field">
          <label htmlFor="model-api-key">API 密钥</label>
          <input
            id="model-api-key"
            type="password"
            ref={keyField}
            autoComplete="off"
            spellCheck={false}
            placeholder={reuse ? '留空沿用该服务商的当前密钥' : '粘贴 ' + service.label + ' 的 API Key'}
            aria-invalid={keyState === 'invalid'}
            aria-describedby={keyState === 'invalid' ? 'model-key-help' : undefined}
            onChange={(e) => {
              const value = e.target.value.trim()
              setKeyState(!value ? 'empty' : keyPattern.test(value) ? 'valid' : 'invalid')
              forgetList()
            }}
          />
          {keyState === 'invalid' && (
            <small id="model-key-help">请输入 8–512 位可见 ASCII 字符，不含空格。</small>
          )}
        </div>
        <div className="field">
          <div className="between">
            <label htmlFor="model-id">模型 ID</label>
            {options.length > 0 && (
              <button type="button" className="link" onClick={() => setManual(!manual)}>
                {manual ? '从列表选择' : '手动输入'}
              </button>
            )}
          </div>
          <div className="model-pick">
            {manual ? (
              <input
                id="model-id"
                type="text"
                autoComplete="off"
                spellCheck={false}
                placeholder="手动输入或从列表选择"
                value={model}
                aria-invalid={!!model && !valid}
                aria-describedby={model && !valid ? 'model-id-help' : undefined}
                onChange={(e) => {
                  setModel(e.target.value)
                  setNotice(undefined)
                }}
              />
            ) : (
              <select
                id="model-id"
                value={model.trim()}
                autoFocus
                onChange={(e) => {
                  setModel(e.target.value)
                  setNotice(undefined)
                }}
              >
                <option value="" disabled>
                  请选择模型（{options.length}）
                </option>
                {model.trim() && !options.includes(model.trim()) && (
                  <option value={model.trim()}>{model.trim()}（手动）</option>
                )}
                {options.map((id) => (
                  <option key={id} value={id}>
                    {id}
                  </option>
                ))}
              </select>
            )}
            <button className="btn" type="button" disabled={!hasKey} onClick={() => void run('models')}>
              {action === 'models' ? (
                <LoaderCircle className="spin" size={15} />
              ) : (
                <ListFilter size={15} />
              )}
              {action === 'models' ? '获取中…' : '获取模型列表'}
            </button>
          </div>
          {model && !valid && (
            <small id="model-id-help">
              请填写模型 ID，而非网址或密钥。最长 150 位，以字母或数字开头，可含 . _ : / -
            </small>
          )}
        </div>
      </fieldset>
      {!confirm && (
        <p className="hint">
          获取列表会向所选服务商发送密钥。测试连接会发送一次简短请求，可能计费，不含仓库内容。启用后可在「新建任务」中使用。
        </p>
      )}
      {confirm && (
        <p className="warning" role="alert">
          停用后将从本机服务中清除当前密钥和模型设置。再次使用时需要重新填写。
        </p>
      )}
      {feedback}
      <footer>
        {confirm ? (
          <>
            <button
              type="button"
              className="btn"
              autoFocus
              disabled={!!action}
              onClick={() => {
                setConfirm(false)
                setNotice(undefined)
              }}
            >
              取消
            </button>
            <button
              type="button"
              className="btn danger"
              disabled={!!action}
              onClick={() => void run('clear')}
            >
              {action === 'clear' ? '清除中…' : '确认停用并清除'}
            </button>
          </>
        ) : (
          <>
            {active.enabled && (
              <button
                className="link model-clear"
                type="button"
                disabled={!!action}
                onClick={() => {
                  setConfirm(true)
                  setNotice(undefined)
                }}
              >
                <Trash2 size={14} />
                停用并清除
              </button>
            )}
            <button
              type="button"
              className="btn"
              disabled={!!action || !hasKey || !valid}
              onClick={() => void run('test')}
            >
              {action === 'test' ? <LoaderCircle className="spin" size={15} /> : <PlugZap size={15} />}
              {action === 'test' ? '测试中…' : '测试连接'}
            </button>
            <button
              type="button"
              className="btn primary"
              disabled={!!action || !hasKey || !valid || !changed}
              onClick={() => void run('enable')}
            >
              {action === 'enable' ? '启用中…' : active.enabled ? '更新配置' : '启用模型'}
            </button>
          </>
        )}
      </footer>
    </div>
  )
}
