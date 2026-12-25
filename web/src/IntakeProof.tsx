import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { FileCheck2 } from 'lucide-react'
import { producers, useApi, type Repo, type Task } from './api'
import { verifyReport } from './intake'
import { IntakeEvidence, IntakeReportView } from './IntakeReport'
import { ChangeGate } from './ChangeGate'
import { Busy, Dialog, Problem } from './ui'

export function useIntakeProof(task: Task, repo: Repo, patch?: string, visible = true) {
  const api = useApi()
  const query = useQuery({
    queryKey: ['intake', task.id, repo.id, repo.revision, task.status],
    enabled: visible && task.mode === 'external',
    staleTime: 0,
    retry: false,
    queryFn: async ({ signal }) => {
      const data = await api.intakeReceipt(task.id, signal)
      await verifyReport(data, repo)
      return data
    },
  })
  const data = query.data
  const mismatch =
    data &&
    (data.task_id !== task.id ||
      data.repo_id !== task.repo_id ||
      data.diff !== task.diff ||
      !data.submittable ||
      data.checks.length !== task.checks.length ||
      data.checks.some(
        ({ name, detail, status }, i) =>
          name !== task.checks[i].name ||
          status !== task.checks[i].status ||
          detail !== task.checks[i].detail,
      ) ||
      (patch && data.patch_sha256 !== patch) ||
      (task.review?.patch_sha256 && task.review.patch_sha256 !== data.patch_sha256) ||
      (task.review?.base_revision && task.review.base_revision !== data.revision))
  const error =
    query.error ?? (mismatch ? new Error('导入凭据与任务、检查记录或讨论不一致，请刷新任务。') : null)
  return {
    error,
    data: error ? undefined : data,
    loading: query.isFetching,
    retry: () => query.refetch(),
  }
}
export function ProofSummary({
  proof,
  full = false,
}: {
  proof: ReturnType<typeof useIntakeProof>
  full?: boolean
}) {
  const { data, error, retry, loading } = proof
  if (loading) return <Busy label="正在核对导入凭据" />
  if (error) return <Problem error={error} retry={retry} />
  if (!data) return null
  if (full) return <IntakeReportView data={data} recorded />
  return (
    <div className="intake-report">
      <p className="hint">自报来源：{producers[data.producer]} · 未验证工具身份</p>
      <ChangeGate gate={data.gate} />
      <IntakeEvidence data={data} />
    </div>
  )
}
export function ProofButton({ task, repo, patch }: { task: Task; repo: Repo; patch?: string }) {
  const [visible, setVisible] = useState(false)
  const proof = useIntakeProof(task, repo, patch, visible)
  return (
    <>
      <button type="button" className="ev-open" aria-haspopup="dialog" onClick={() => setVisible(true)}>
        <FileCheck2 size={14} />
        导入凭据
      </button>
      {visible && (
        <Dialog title="导入凭据" close={() => setVisible(false)} large>
          <ProofSummary proof={proof} full />
        </Dialog>
      )}
    </>
  )
}
