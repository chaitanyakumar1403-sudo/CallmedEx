/**
 * PrescriptionView — NMC 2026 Digital E-Prescription Display
 * Used in Patient Dashboard, Reports, and Post-Consultation Screen.
 */
'use client';

import { toast } from 'sonner';

interface Medicine {
  generic_name?: string;
  name?: string;
  form?: string;
  dosage?: string;
  dose?: string;
  frequency?: string;
  freq?: string;
  duration?: string;
  days?: string;
  route?: string;
  instructions?: string;
  notes?: string;
}

export interface PrescriptionData {
  id?: string;
  consultation_id?: string;
  summary?: string;
  clinical_notes?: string;
  diagnosis?: string;
  medicines: Medicine[];
  investigations?: string[];
  lab_tests?: string[];
  advice?: string[];
  requires_followup?: boolean;
  followup_in_days?: number | null;
  generated_eprescription_url?: string;
  doctor_name?: string;
  doctor_qualification?: string;
  doctor_reg_number?: string;
  patient_name?: string;
  rx_sent_to_email?: string;
  rx_sent_at?: string;
  created_at?: string;
}

interface PrescriptionViewProps {
  prescription: PrescriptionData;
  doctorName: string;
  consultationId: string;
  consultationDate: string;
  onClose?: () => void;
  onDownload?: () => void;
  hideFulfillmentActions?: boolean;
}

export default function PrescriptionView({
  prescription,
  doctorName,
  consultationId,
  consultationDate,
  onClose,
  onDownload,
  hideFulfillmentActions = false,
}: PrescriptionViewProps) {
  const meds = prescription.medicines || [];
  const labs = prescription.lab_tests?.length
    ? prescription.lab_tests
    : (prescription.investigations || []);
  const notesText = prescription.clinical_notes || prescription.summary || '';
  const displayDoctor = prescription.doctor_name || doctorName || 'Consulting Doctor';

  const handleShare = () => {
    const medLines = meds
      .map((m) => {
        const nm = m.generic_name || m.name || 'Medicine';
        const formRoute = [m.form, m.route].filter(Boolean).join(' · ');
        const dose = m.dosage || m.dose || '';
        const freq = m.frequency || m.freq || '';
        const dur = m.duration || m.days || '';
        return `• ${nm}${formRoute ? ` (${formRoute})` : ''} — ${dose}, ${freq}, ${dur}`;
      })
      .join('\n');
    const text = `Digital E-Prescription from ${displayDoctor}\nDiagnosis: ${prescription.diagnosis || 'Consultation'}\n\nMedicines:\n${medLines || 'None'}\n${labs.length ? `\nLab Tests:\n${labs.map((l) => `• ${l}`).join('\n')}\n` : ''}\n${prescription.requires_followup ? `Follow-up in ${prescription.followup_in_days || 7} days` : ''}\n\nGenerated via CallMedex`;

    if (navigator.share) {
      navigator.share({ title: 'CallMedex E-Prescription', text }).catch(() => {});
    } else if (navigator.clipboard) {
      navigator.clipboard.writeText(text);
      toast.success('Prescription copied to clipboard!');
    }
  };

  const handlePrint = () => {
    if (onDownload) {
      onDownload();
    } else if (typeof window !== 'undefined') {
      window.print();
    }
  };

  const formatDate = (dateStr: string) => {
    if (!dateStr) return 'Today';
    try {
      return new Date(dateStr).toLocaleDateString('en-IN', {
        day: 'numeric',
        month: 'long',
        year: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return dateStr;
    }
  };

  return (
    <div className="prescription">
      {/* Header */}
      <div className="prescription__header">
        <div className="prescription__title">
          <h3>Digital E-Prescription (NMC 2026)</h3>
          <p>
            Ref: {(consultationId || prescription.id || 'CMX').slice(0, 8).toUpperCase()}
            {prescription.patient_name ? ` · Patient: ${prescription.patient_name}` : ''}
          </p>
        </div>
        <div className="prescription__doctor">
          <strong>{displayDoctor}</strong>
          {prescription.doctor_qualification && (
            <span style={{ display: 'block', opacity: 0.9 }}>{prescription.doctor_qualification}</span>
          )}
          {prescription.doctor_reg_number && (
            <span style={{ display: 'block', opacity: 0.9 }}>Reg: {prescription.doctor_reg_number}</span>
          )}
          <span>{formatDate(consultationDate)}</span>
        </div>
      </div>

      {/* Diagnosis & Clinical Summary */}
      <div className="prescription__section">
        <h4>Diagnosis &amp; Clinical Notes</h4>
        {prescription.diagnosis && (
          <p style={{ marginBottom: 8, fontWeight: 700, color: 'var(--color-navy, #0f172a)' }}>
            Diagnosis: {prescription.diagnosis}
          </p>
        )}
        {notesText && <p>{notesText}</p>}
        {prescription.rx_sent_to_email && (
          <p style={{ marginTop: 8, fontSize: '0.8rem', color: '#0369a1' }}>
            Emailed to: <strong>{prescription.rx_sent_to_email}</strong>
          </p>
        )}
      </div>

      {/* Medicines & Injections */}
      <div className="prescription__section">
        <h4>℞ Prescribed Medications ({meds.length})</h4>
        <div className="prescription__note">
          NMC Telemedicine Compliant · Generic names &amp; administration routes listed
        </div>
        {meds.length === 0 ? (
          <p style={{ color: '#64748b', fontStyle: 'italic' }}>No medications prescribed.</p>
        ) : (
          <div className="prescription__medicines">
            {meds.map((med, i) => {
              const medName = med.generic_name || med.name || 'Medicine';
              const dosage = med.dosage || med.dose || '';
              const frequency = med.frequency || med.freq || '';
              const duration = med.duration || med.days || '';
              const instructions = med.instructions || med.notes || '';
              const formRoute = [med.form, med.route].filter(Boolean).join(' · ');
              return (
                <div key={i} className="prescription__med-card">
                  <div className="prescription__med-number">{i + 1}</div>
                  <div className="prescription__med-details">
                    <strong>
                      {medName}{' '}
                      {formRoute && (
                        <span
                          style={{
                            fontSize: '0.72rem',
                            fontWeight: 600,
                            background: '#e0f2fe',
                            color: '#0369a1',
                            padding: '2px 7px',
                            borderRadius: 6,
                            marginLeft: 6,
                          }}
                        >
                          {formRoute}
                        </span>
                      )}
                    </strong>
                    <div className="prescription__med-info">
                      {dosage && <span>Dose: {dosage}</span>}
                      {frequency && <span>Freq: {frequency}</span>}
                      {duration && <span>Duration: {duration}</span>}
                      {instructions && <span>Note: {instructions}</span>}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Investigations */}
      {labs.length > 0 && (
        <div className="prescription__section">
          <h4>Advised Lab Tests &amp; Scans ({labs.length})</h4>
          <ul className="prescription__list">
            {labs.map((inv, i) => (
              <li key={i}>{inv}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Advice */}
      {prescription.advice && prescription.advice.length > 0 && (
        <div className="prescription__section">
          <h4>Advice &amp; Recommendations</h4>
          <ul className="prescription__list">
            {prescription.advice.map((adv, i) => (
              <li key={i}>{adv}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Follow-up */}
      <div className="prescription__followup">
        {prescription.requires_followup ? (
          <div className="prescription__followup-yes">
            <div>
              <strong>Follow-up Recommended</strong>
              <p>Schedule a follow-up in {prescription.followup_in_days || 7} days</p>
            </div>
            <a href="/consultation" className="btn btn-teal btn-sm">
              Book Follow-up
            </a>
          </div>
        ) : (
          <div className="prescription__followup-no">
            <p>Contact your doctor if symptoms persist or worsen.</p>
          </div>
        )}
      </div>

      {/* 1-Click Post-Consultation Action Hub */}
      {consultationId && !hideFulfillmentActions && (
        <div style={{ backgroundColor: '#f0fdf4', border: '1.5px solid #22c55e', borderRadius: 12, padding: 18, margin: '18px 24px', textAlign: 'center' }}>
          <h4 style={{ margin: '0 0 8px 0', color: '#15803d', fontSize: '1rem' }}>1-Click Care Fulfillment</h4>
          <p style={{ margin: '0 0 14px 0', fontSize: '0.86rem', color: '#166534' }}>
            Order your prescribed medicines or book home sample collection directly from this prescription:
          </p>

          <div style={{ display: 'flex', gap: 10, justifyContent: 'center', flexWrap: 'wrap' }}>
            {meds.length > 0 && (
              <button
                type="button"
                className="btn btn-teal btn-sm"
                style={{ fontWeight: 700, background: '#16a34a', color: 'white', minHeight: 42 }}
                onClick={async () => {
                  try {
                    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : '';
                    const apiBase = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
                    const res = await fetch(`${apiBase}/api/telemed/order-prescribed`, {
                      method: 'POST',
                      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
                      body: JSON.stringify({ consultation_id: consultationId, action_type: 'pharmacy' }),
                    });
                    const data = await res.json();
                    if (res.ok && data.success) {
                      toast.success(data.message || 'Prescribed medicines routed to nearby partner pharmacy!');
                    } else {
                      toast.error(data.message || data.detail || 'Could not place medicine order.');
                    }
                  } catch {
                    toast.error('Failed to create medicine order. Please try again.');
                  }
                }}
              >
                Order Medicines for Home Delivery
              </button>
            )}

            {labs.length > 0 && (
              <button
                type="button"
                className="btn btn-primary btn-sm"
                style={{ fontWeight: 700, background: '#2563eb', color: 'white', minHeight: 42 }}
                onClick={async () => {
                  try {
                    const token = typeof window !== 'undefined' ? localStorage.getItem('token') : '';
                    const apiBase = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';
                    const res = await fetch(`${apiBase}/api/telemed/order-prescribed`, {
                      method: 'POST',
                      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
                      body: JSON.stringify({ consultation_id: consultationId, action_type: 'diagnostics' }),
                    });
                    const data = await res.json();
                    if (res.ok && data.success) {
                      toast.success(data.message || 'Home sample collection requested!');
                    } else {
                      toast.error(data.message || data.detail || 'Could not book sample collection.');
                    }
                  } catch {
                    toast.error('Failed to book sample collection. Please try again.');
                  }
                }}
              >
                Book Home Sample Collection
              </button>
            )}
          </div>
        </div>
      )}

      {/* Actions */}
      <div className="prescription__actions">
        <button type="button" className="btn btn-primary" onClick={handlePrint}>
          Print / Save PDF
        </button>
        <button type="button" className="btn btn-secondary" onClick={handleShare}>
          Share Prescription
        </button>
        {onClose && (
          <button type="button" className="btn btn-secondary" onClick={onClose}>
            Close
          </button>
        )}
      </div>

      {/* Disclaimer */}
      <div className="prescription__disclaimer">
        <p>
          Digitally reviewed and signed by {displayDoctor}. Complies with NMC Telemedicine Practice Guidelines
          and DPDP Act 2023. Valid across licensed pharmacies and diagnostic centres.
        </p>
      </div>
    </div>
  );
}
