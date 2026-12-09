import { useState } from 'react';
import { request } from './api';
import type { Feedback, Rule } from './types';

type Ref = { rule_id: string; version: number };
type AgentRun = {
  run_id: string; created_at: string; protocol: string; status: string;
  stale: boolean; model_calls: number; error: string | null;
  feedback_sha256: string; source_sha256: string; snapshot_sha256: string;
  trace: { action: string; status: string; rules: Ref[] }[];
  result: {
    outcome: 'draft_rule' | 'reuse_rule' | 'one_off' | 'clarify';
    summary: string; evidence_quote: string; candidate: Rule | null; rule: Ref | null;
  } | null;
};
const outcomes = {
  draft_rule: '建议新规则', reuse_rule: '建议沿用旧规则',
  one_off: '建议仅作一次性修改', clarify: '建议人工澄清',
};
const actions: Record<string, string> = {
  search_rules: '检索适用规则', inspect_rule: '读取指定规则版本',
  finish: '提交分类与建议', model_response: '读取模型响应',
};

export function FeedbackAgent({ item, busy, run, draft }: {
  item: Feedback; busy: boolean;
  run: (task: () => Promise<void>) => void;
  draft: (rule: Rule) => void;
}) {
  const [consent, setConsent] = useState(false);
  const [records, setRecords] = useState<AgentRun[]>([]);
  const endpoint = '/feedback/' + encodeURIComponent(item.id) + '/agent-runs';
  async function refresh() {
    const history = await request<AgentRun[]>(endpoint);
    setRecords(history);
    return history;
  }
  return <details className="evidence">
    <summary>批注分流 Agent</summary>
    <p className="muted">Agent 自行决定是否检索、读取哪个规则版本，以及该起草、沿用还是请你判断。
      最多调用模型四次，不会自行修改论文、确认分类或批准规则。</p>
    <label><input type="checkbox" checked={consent} disabled={busy}
      onChange={event => setConsent(event.target.checked)} />
      同意将本条批注片段、分类、章节及检索到的适用规则片段发送至已配置的兼容 API</label>
    <div className="actions">
      <button disabled={busy || !consent || !item.quote.trim()} onClick={() => run(async () => {
        setConsent(false);
        await request<AgentRun>(endpoint, { expected_sha256: item.sha256, allow_provider: true });
        await refresh();
      })}>运行批注 Agent</button>
      <button disabled={busy} onClick={() => run(async () => { await refresh(); })}>查看 Agent 历史</button>
    </div>
    {records.map(record => <article className="evidence" key={record.run_id}>
      <small>{record.created_at} · {record.run_id} · {record.model_calls} 次模型调用</small>
      {record.stale && <p role="alert">运行依据已变化，仅可查看历史；请重新运行后再起草。</p>}
      {record.status !== 'completed' && <p role="status">Agent 未生成可用建议：{
        record.error === 'provider_not_configured'
          ? '请配置兼容 API 模型服务' : record.error || '未完成'}</p>}
      {record.result && <>
        <h5>{outcomes[record.result.outcome]}</h5>
        <p>{record.result.summary}</p>
        <blockquote>{record.result.evidence_quote}</blockquote>
        {record.result.rule && <p>建议沿用：{record.result.rule.rule_id} · v{record.result.rule.version}</p>}
        {record.result.candidate && <>
          <h6>{record.result.candidate.short_title}</h6>
          <p>{record.result.candidate.statement}</p>
          <button disabled={busy || record.stale} onClick={() => run(async () => {
            const current = (await refresh()).find(row => row.run_id === record.run_id);
            if (current && !current.stale && current.result?.candidate) draft(current.result.candidate);
          })}>编辑 Agent 草稿</button>
        </>}
      </>}
      <details>
        <summary>查看工具轨迹与证据指纹</summary>
        <ol>{record.trace.map((step, index) => <li key={index}>
          {actions[step.action] ?? step.action} · {step.status === 'ok' ? '成功' : '拦截'}
          {step.rules.length > 0 && ' · ' + step.rules.map(ref => `${ref.rule_id} v${ref.version}`).join('、')}
        </li>)}</ol>
        <p>协议：{record.protocol}</p>
        <p>批注 SHA-256：<code>{record.feedback_sha256}</code></p>
        <p>来源 SHA-256：<code>{record.source_sha256}</code></p>
        <p>快照 SHA-256：<code>{record.snapshot_sha256}</code></p>
      </details>
    </article>)}
  </details>;
}
