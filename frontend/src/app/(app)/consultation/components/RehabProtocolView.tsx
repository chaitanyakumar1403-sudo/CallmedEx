'use client';

import {
  Activity,
  AlertTriangle,
  Calendar,
  CheckCircle2,
  ClipboardList,
  Copy,
  Printer,
  ShieldCheck,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { PhysioAssessmentRecord, PhysioExercisePlanRecord } from '@/lib/api';

interface RehabProtocolViewProps {
  assessment?: PhysioAssessmentRecord | null;
  exercisePlan?: PhysioExercisePlanRecord | null;
  providerName?: string;
  providerQualification?: string;
  providerRegNumber?: string;
  clinicName?: string;
  onClose?: () => void;
}

function formatDate(dateStr?: string | null): string {
  if (!dateStr) return '';
  const d = new Date(dateStr);
  if (Number.isNaN(d.getTime())) return dateStr;
  return d.toLocaleDateString('en-IN', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
  });
}

function romPercent(measured?: number | null, normal?: number | null): number | null {
  if (measured == null || normal == null || normal <= 0) return null;
  return Math.max(0, Math.min(100, Math.round((measured / normal) * 100)));
}

export default function RehabProtocolView({
  assessment,
  exercisePlan,
  providerName,
  providerQualification,
  providerRegNumber,
  clinicName,
  onClose,
}: RehabProtocolViewProps) {
  const displayProvider = (providerName || 'Physiotherapist').trim();
  const exercises = exercisePlan?.exercises || [];
  const advice = exercisePlan?.home_care_advice || [];
  const pct = romPercent(assessment?.rom_measured_deg, assessment?.rom_normal_deg);
  const createdDate = exercisePlan?.created_at || assessment?.created_at;

  const handleCopySummary = async () => {
    const lines: string[] = [
      'CallMedex Physiotherapy Rehabilitation & Exercise Protocol',
      `Physiotherapist: ${displayProvider}`,
      providerQualification ? `Qualification: ${providerQualification}` : '',
      providerRegNumber ? `Registration: ${providerRegNumber}` : '',
      assessment
        ? `Region: ${assessment.affected_region} (${assessment.side})${assessment.vas_pain_score != null ? ` | VAS: ${assessment.vas_pain_score}/10` : ''}${assessment.rom_measured_deg != null ? ` | ROM: ${assessment.rom_measured_deg}°${assessment.rom_normal_deg != null ? ` / ${assessment.rom_normal_deg}°` : ''}` : ''}`
        : '',
      exercisePlan ? `Protocol: ${exercisePlan.title}` : '',
      ...exercises.map((ex, idx) => {
        const parts = [
          ex.sets ? `${ex.sets} sets` : '',
          ex.reps ? `${ex.reps} reps` : '',
          ex.hold_seconds ? `hold ${ex.hold_seconds}s` : '',
          ex.frequency_per_day ? `${ex.frequency_per_day}x/day` : '',
          ex.duration_weeks ? `${ex.duration_weeks} wks` : '',
        ].filter(Boolean);
        return `${idx + 1}. ${ex.name}${parts.length ? ` — ${parts.join(', ')}` : ''}${ex.instructions ? ` (${ex.instructions})` : ''}`;
      }),
      advice.length ? `Home Care: ${advice.join('; ')}` : '',
      exercisePlan?.followup_in_days ? `Follow-up in ${exercisePlan.followup_in_days} days` : '',
    ].filter(Boolean);

    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      toast.success('Rehab protocol copied to clipboard.');
    } catch {
      toast.error('Could not copy protocol. Please use Print / Save PDF.');
    }
  };

  if (!assessment && !exercisePlan) {
    return (
      <div className="cm-rehab-card">
        <div className="cm-rehab-body">
          <div className="cm-pt-banner">
            <ClipboardList size={18} />
            <span>No physiotherapy assessment or exercise protocol has been issued yet.</span>
          </div>
          {onClose && (
            <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={onClose}>
              Close
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="cm-rehab-card">
      <div className="cm-rehab-head">
        <div>
          <h3 className="cm-rehab-head__title">Physiotherapy Rehabilitation &amp; Exercise Protocol</h3>
          <p className="cm-rehab-head__sub">
            {displayProvider}
            {providerQualification ? ` · ${providerQualification}` : ''}
            {providerRegNumber ? ` · Reg: ${providerRegNumber}` : ''}
            {clinicName ? ` · ${clinicName}` : ''}
          </p>
          {createdDate && (
            <p className="cm-rehab-head__sub">Issued {formatDate(createdDate)}</p>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            className="cm-btn cm-btn--secondary cm-btn--sm"
            onClick={onClose}
            aria-label="Close rehab protocol"
          >
            <X size={15} /> Close
          </button>
        )}
      </div>

      <div className="cm-rehab-body">
        {assessment && (
          <section className="cm-rehab-section">
            <h4 className="cm-rehab-section__title">
              <Activity size={16} /> Clinical Assessment Summary
            </h4>
            <div className="cm-rehab-metrics">
              <div className="cm-rehab-metric">
                <div className="cm-rehab-metric__label">Region &amp; Side</div>
                <div className="cm-rehab-metric__val">
                  {assessment.affected_region} ({assessment.side})
                </div>
              </div>
              {assessment.vas_pain_score != null && (
                <div className="cm-rehab-metric">
                  <div className="cm-rehab-metric__label">VAS Pain Score</div>
                  <div className="cm-rehab-metric__val">{assessment.vas_pain_score} / 10</div>
                </div>
              )}
              {assessment.rom_measured_deg != null && (
                <div className="cm-rehab-metric">
                  <div className="cm-rehab-metric__label">
                    {assessment.rom_motion || 'Measured ROM'}
                  </div>
                  <div className="cm-rehab-metric__val">
                    {assessment.rom_measured_deg}°
                    {assessment.rom_normal_deg != null ? ` / ${assessment.rom_normal_deg}°` : ''}
                  </div>
                  {pct != null && (
                    <div className="cm-rehab-bar" aria-label={`ROM ${pct}% of normal`}>
                      <progress className="cm-rehab-bar__fill" max={100} value={pct} />
                    </div>
                  )}
                </div>
              )}
              {assessment.mmt_grade && (
                <div className="cm-rehab-metric">
                  <div className="cm-rehab-metric__label">MMT Strength Grade</div>
                  <div className="cm-rehab-metric__val">{assessment.mmt_grade}</div>
                </div>
              )}
            </div>

            {assessment.chief_complaint && (
              <p className="cm-pt-option__sub">
                <strong>Chief Complaint:</strong> {assessment.chief_complaint}
              </p>
            )}

            <div className="cm-tr-chip-row">
              <span className={assessment.red_flags_screened ? 'cm-pill cm-pill--done' : 'cm-pill cm-pill--waiting'}>
                <ShieldCheck size={12} />{' '}
                {assessment.red_flags_screened ? 'Red flags screened' : 'Red flags not recorded'}
              </span>
              {(assessment.modalities_used || []).map((mod) => (
                <span key={mod} className="cm-pill cm-pill--active">
                  {mod}
                </span>
              ))}
            </div>

            {assessment.red_flags_notes && (
              <div className="cm-pt-banner cm-pt-banner--warn">
                <AlertTriangle size={16} />
                <span>
                  <strong>Red Flag Notes:</strong> {assessment.red_flags_notes}
                </span>
              </div>
            )}

            {assessment.functional_notes && (
              <p className="cm-pt-option__sub">
                <strong>Functional Notes:</strong> {assessment.functional_notes}
              </p>
            )}
            {assessment.precautions && (
              <div className="cm-pt-banner cm-pt-banner--warn">
                <AlertTriangle size={16} />
                <span>
                  <strong>Precautions:</strong> {assessment.precautions}
                </span>
              </div>
            )}
          </section>
        )}

        {exercisePlan && (
          <section className="cm-rehab-section">
            <h4 className="cm-rehab-section__title">
              <ClipboardList size={16} /> {exercisePlan.title}
            </h4>

            {exercises.length === 0 ? (
              <p className="cm-pt-option__sub">No specific exercises listed in this protocol.</p>
            ) : (
              <div className="cm-rehab-table-wrap">
                <table className="cm-rehab-table">
                  <thead>
                    <tr>
                      <th>Exercise</th>
                      <th>Sets / Reps</th>
                      <th>Hold</th>
                      <th>Frequency</th>
                      <th>Instructions &amp; Precaution</th>
                    </tr>
                  </thead>
                  <tbody>
                    {exercises.map((ex, i) => (
                      <tr key={`${ex.name}-${i}`}>
                        <td>
                          <strong>{ex.name}</strong>
                          {ex.duration_weeks ? ` (${ex.duration_weeks} wk${ex.duration_weeks > 1 ? 's' : ''})` : ''}
                        </td>
                        <td>
                          {ex.sets != null ? `${ex.sets} × ` : ''}
                          {ex.reps != null ? `${ex.reps}` : ex.sets != null ? '—' : 'As advised'}
                        </td>
                        <td>{ex.hold_seconds != null && ex.hold_seconds > 0 ? `${ex.hold_seconds}s` : '—'}</td>
                        <td>
                          {ex.frequency_per_day != null ? `${ex.frequency_per_day}× / day` : 'As advised'}
                        </td>
                        <td>
                          {ex.instructions || 'Follow physiotherapist demonstration.'}
                          {ex.precaution ? ` Precaution: ${ex.precaution}` : ''}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {advice.length > 0 && (
              <div>
                <div className="cm-pt-field-label">Home Care Advice</div>
                <ul className="cm-pt-policy-list">
                  {advice.map((item, idx) => (
                    <li key={idx}>{item}</li>
                  ))}
                </ul>
              </div>
            )}

            {(exercisePlan.next_session_goal || exercisePlan.followup_in_days != null) && (
              <div className="cm-pt-banner cm-pt-banner--info">
                <Calendar size={16} />
                <div>
                  {exercisePlan.followup_in_days != null && (
                    <div>
                      <strong>Recommended Follow-up:</strong> In {exercisePlan.followup_in_days} day
                      {exercisePlan.followup_in_days === 1 ? '' : 's'}
                    </div>
                  )}
                  {exercisePlan.next_session_goal && (
                    <div>
                      <strong>Next Session Goal:</strong> {exercisePlan.next_session_goal}
                    </div>
                  )}
                </div>
              </div>
            )}

            {exercisePlan.emailed_at && (
              <div className="cm-pt-banner cm-pt-banner--ok">
                <CheckCircle2 size={16} />
                <span>
                  Protocol emailed{exercisePlan.emailed_to ? ` to ${exercisePlan.emailed_to}` : ''} on{' '}
                  {formatDate(exercisePlan.emailed_at)}.
                </span>
              </div>
            )}
          </section>
        )}

        <p className="cm-pt-option__sub">
          Note: This is a physiotherapy rehabilitation and exercise protocol — not a medical drug prescription. Stop any exercise that causes sharp pain, dizziness, or numbness and contact your physiotherapist.
        </p>
      </div>

      <div className="cm-rehab-actions">
        <button type="button" className="cm-btn cm-btn--primary cm-btn--sm" onClick={() => window.print()}>
          <Printer size={14} /> Print / Save PDF
        </button>
        <button type="button" className="cm-btn cm-btn--secondary cm-btn--sm" onClick={handleCopySummary}>
          <Copy size={14} /> Copy Summary
        </button>
      </div>
    </div>
  );
}
