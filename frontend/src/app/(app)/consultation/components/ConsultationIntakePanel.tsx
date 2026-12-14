'use client';

import { useState, useEffect, useCallback, useRef } from 'react';
import {
  FileText,
  Upload,
  Camera,
  Trash2,
  CheckCircle2,
  AlertCircle,
  HeartPulse,
  Pill,
  ExternalLink,
  Loader2,
  ClipboardList,
  X,
} from 'lucide-react';
import { telemedAPI } from '@/lib/api';

export interface ConsultationAttachment {
  id: string;
  category: 'prescription' | 'lab_report' | 'symptom_photo' | 'other' | string;
  title: string;
  notes?: string;
  mime_type?: string;
  file_size_bytes?: number;
  signed_url?: string;
  created_at?: string;
}

export interface ConsultationIntakeData {
  symptoms?: string;
  duration?: string;
  pain_score?: number;
  active_medications?: string;
  allergies?: string;
  vitals?: {
    bp?: string;
    temp?: string;
    pulse?: string;
    spo2?: string;
    sugar?: string;
  };
  updated_at?: string;
}

interface ConsultationIntakePanelProps {
  bookingId?: string;
  consultationId?: string;
  doctorName?: string;
  initialIntake?: ConsultationIntakeData | null;
  initialAttachments?: ConsultationAttachment[];
  compact?: boolean;
  onIntakeSaved?: (intake: ConsultationIntakeData) => void;
  onAttachmentsChange?: (attachments: ConsultationAttachment[]) => void;
}

const CATEGORY_LABELS: Record<string, string> = {
  prescription: 'Prior Prescription',
  lab_report: 'Lab Report',
  symptom_photo: 'Symptom Photo',
  other: 'Other Medical Doc',
};

export default function ConsultationIntakePanel({
  bookingId,
  consultationId,
  doctorName = 'your doctor',
  initialIntake,
  initialAttachments,
  compact = false,
  onIntakeSaved,
  onAttachmentsChange,
}: ConsultationIntakePanelProps) {
  const [activeTab, setActiveTab] = useState<'upload' | 'concerns'>('upload');

  // Concerns & Vitals state
  const [symptoms, setSymptoms] = useState(initialIntake?.symptoms || '');
  const [duration, setDuration] = useState(initialIntake?.duration || '');
  const [painScore, setPainScore] = useState<number>(initialIntake?.pain_score ?? 4);
  const [activeMedications, setActiveMedications] = useState(initialIntake?.active_medications || '');
  const [allergies, setAllergies] = useState(initialIntake?.allergies || '');
  const [bp, setBp] = useState(initialIntake?.vitals?.bp || '');
  const [temp, setTemp] = useState(initialIntake?.vitals?.temp || '');
  const [pulse, setPulse] = useState(initialIntake?.vitals?.pulse || '');
  const [spo2, setSpo2] = useState(initialIntake?.vitals?.spo2 || '');
  const [sugar, setSugar] = useState(initialIntake?.vitals?.sugar || '');
  const [savingIntake, setSavingIntake] = useState(false);
  const [intakeMsg, setIntakeMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);

  // Attachments state
  const [attachments, setAttachments] = useState<ConsultationAttachment[]>(initialAttachments || []);
  const [category, setCategory] = useState<'prescription' | 'lab_report' | 'symptom_photo' | 'other'>('prescription');
  const [docTitle, setDocTitle] = useState('');
  const [docNotes, setDocNotes] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadMsg, setUploadMsg] = useState<{ type: 'ok' | 'err'; text: string } | null>(null);
  const [previewDoc, setPreviewDoc] = useState<ConsultationAttachment | null>(null);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);

  const hydrateFromServer = useCallback(async () => {
    if (!bookingId && !consultationId) return;
    try {
      const data = await telemedAPI.getIntake({ bookingId, consultationId });
      if (data?.intake) {
        const i = data.intake;
        if (i.symptoms !== undefined) setSymptoms(i.symptoms || '');
        if (i.duration !== undefined) setDuration(i.duration || '');
        if (i.pain_score !== undefined) setPainScore(Number(i.pain_score) || 4);
        if (i.active_medications !== undefined) setActiveMedications(i.active_medications || '');
        if (i.allergies !== undefined) setAllergies(i.allergies || '');
        if (i.vitals) {
          setBp(i.vitals.bp || '');
          setTemp(i.vitals.temp || '');
          setPulse(i.vitals.pulse || '');
          setSpo2(i.vitals.spo2 || '');
          setSugar(i.vitals.sugar || '');
        }
      }
      if (Array.isArray(data?.attachments)) {
        setAttachments(data.attachments);
        onAttachmentsChange?.(data.attachments);
      }
    } catch {
      // non-fatal on pre-load
    }
  }, [bookingId, consultationId, onAttachmentsChange]);

  useEffect(() => {
    if (initialIntake) {
      setSymptoms(initialIntake.symptoms || '');
      setDuration(initialIntake.duration || '');
      if (initialIntake.pain_score !== undefined) setPainScore(initialIntake.pain_score);
      setActiveMedications(initialIntake.active_medications || '');
      setAllergies(initialIntake.allergies || '');
      setBp(initialIntake.vitals?.bp || '');
      setTemp(initialIntake.vitals?.temp || '');
      setPulse(initialIntake.vitals?.pulse || '');
      setSpo2(initialIntake.vitals?.spo2 || '');
      setSugar(initialIntake.vitals?.sugar || '');
    }
  }, [initialIntake]);

  useEffect(() => {
    if (initialAttachments !== undefined) {
      setAttachments(initialAttachments);
    }
  }, [initialAttachments]);

  const didMountHydrateRef = useRef(false);
  useEffect(() => {
    if (didMountHydrateRef.current) return;
    if (bookingId || consultationId) {
      didMountHydrateRef.current = true;
      if (!initialIntake || initialAttachments === undefined) {
        hydrateFromServer();
      }
    }
  }, [bookingId, consultationId, initialIntake, initialAttachments, hydrateFromServer]);

  const handleSaveConcerns = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!symptoms.trim()) {
      setIntakeMsg({ type: 'err', text: 'Please describe your health concern or symptoms.' });
      return;
    }
    setSavingIntake(true);
    setIntakeMsg(null);
    try {
      const vitals = {
        ...(bp.trim() ? { bp: bp.trim() } : {}),
        ...(temp.trim() ? { temp: temp.trim() } : {}),
        ...(pulse.trim() ? { pulse: pulse.trim() } : {}),
        ...(spo2.trim() ? { spo2: spo2.trim() } : {}),
        ...(sugar.trim() ? { sugar: sugar.trim() } : {}),
      };
      const res = await telemedAPI.submitPreIntake({
        booking_id: bookingId,
        consultation_id: consultationId,
        symptoms: symptoms.trim(),
        duration: duration.trim(),
        pain_score: painScore,
        active_medications: activeMedications.trim(),
        allergies: allergies.trim(),
        vitals,
      });
      setIntakeMsg({ type: 'ok', text: `Shared your concerns & vitals with ${doctorName}.` });
      if (res?.intake) onIntakeSaved?.(res.intake);
    } catch (err: any) {
      setIntakeMsg({ type: 'err', text: err?.message || 'Could not save your concerns. Please try again.' });
    } finally {
      setSavingIntake(false);
    }
  };

  const handleFileSelected = async (file: File | null) => {
    if (!file) return;
    if (file.size > 10 * 1024 * 1024) {
      setUploadMsg({ type: 'err', text: 'File is larger than 10 MB. Please choose a smaller photo or PDF.' });
      return;
    }
    setUploading(true);
    setUploadMsg(null);
    try {
      const fd = new FormData();
      fd.append('file', file);
      if (bookingId) fd.append('booking_id', bookingId);
      if (consultationId) fd.append('consultation_id', consultationId);
      fd.append('category', category);
      fd.append('title', docTitle.trim() || file.name);
      fd.append('notes', docNotes.trim());

      const res = await telemedAPI.uploadAttachment(fd);
      if (res?.attachment) {
        const next = [res.attachment, ...attachments];
        setAttachments(next);
        onAttachmentsChange?.(next);
        setDocTitle('');
        setDocNotes('');
        setUploadMsg({ type: 'ok', text: `Uploaded "${res.attachment.title}" — visible to ${doctorName}.` });
      }
    } catch (err: any) {
      setUploadMsg({ type: 'err', text: err?.message || 'Upload failed. Only JPG, PNG, WebP, or PDF up to 10 MB are accepted.' });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
      if (cameraInputRef.current) cameraInputRef.current.value = '';
    }
  };

  const handleDeleteAttachment = async (attId: string) => {
    try {
      await telemedAPI.deleteAttachment(attId);
      const next = attachments.filter((a) => a.id !== attId);
      setAttachments(next);
      onAttachmentsChange?.(next);
    } catch (err: any) {
      setUploadMsg({ type: 'err', text: err?.message || 'Could not remove attachment.' });
    }
  };

  return (
    <div
      style={{
        background: '#ffffff',
        border: '1px solid #e2e8f0',
        borderRadius: 16,
        overflow: 'hidden',
        textAlign: 'left',
      }}
    >
      {/* Tabs */}
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          borderBottom: '1px solid #e2e8f0',
          background: '#f8fafc',
          padding: '6px 8px 0',
          gap: 6,
        }}
      >
        <button
          type="button"
          onClick={() => setActiveTab('upload')}
          style={{
            flex: '1 1 150px',
            padding: compact ? '10px 8px' : '12px 12px',
            border: 'none',
            borderBottom: activeTab === 'upload' ? '3px solid #0284c7' : '3px solid transparent',
            background: activeTab === 'upload' ? '#ffffff' : 'transparent',
            color: activeTab === 'upload' ? '#0f172a' : '#64748b',
            fontWeight: 700,
            fontSize: compact ? '0.8rem' : '0.85rem',
            borderTopLeftRadius: 10,
            borderTopRightRadius: 10,
            cursor: 'pointer',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 6,
            minHeight: 44,
          }}
        >
          <Camera size={15} style={{ flexShrink: 0 }} />
          <span>Upload Reports</span>
          {attachments.length > 0 && (
            <span
              style={{
                background: '#e0f2fe',
                color: '#0369a1',
                borderRadius: 999,
                padding: '1px 7px',
                fontSize: '0.72rem',
                fontWeight: 700,
              }}
            >
              {attachments.length}
            </span>
          )}
        </button>

        <button
          type="button"
          onClick={() => setActiveTab('concerns')}
          style={{
            flex: '1 1 150px',
            padding: compact ? '10px 8px' : '12px 12px',
            border: 'none',
            borderBottom: activeTab === 'concerns' ? '3px solid #0284c7' : '3px solid transparent',
            background: activeTab === 'concerns' ? '#ffffff' : 'transparent',
            color: activeTab === 'concerns' ? '#0f172a' : '#64748b',
            fontWeight: 700,
            fontSize: compact ? '0.8rem' : '0.85rem',
            borderTopLeftRadius: 10,
            borderTopRightRadius: 10,
            cursor: 'pointer',
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 6,
            minHeight: 44,
          }}
        >
          <ClipboardList size={15} style={{ flexShrink: 0 }} />
          <span>Your Concerns &amp; Vitals</span>
          {symptoms.trim() && (
            <CheckCircle2 size={14} color="#16a34a" />
          )}
        </button>
      </div>

      {/* Tab 1: Upload Prescriptions, Lab Reports & Symptom Photos */}
      {activeTab === 'upload' && (
        <div style={{ padding: compact ? 14 : 20, display: 'flex', flexDirection: 'column', gap: 14 }}>
          <div style={{ fontSize: '0.82rem', color: '#475569', lineHeight: 1.5 }}>
            Share photos or PDFs of previous prescriptions, lab test reports, or visible symptoms so{' '}
            <strong>{doctorName}</strong> can review them live during your consultation.
          </div>

          {/* Category pills */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {(['prescription', 'lab_report', 'symptom_photo', 'other'] as const).map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setCategory(cat)}
                style={{
                  padding: '7px 12px',
                  borderRadius: 999,
                  fontSize: '0.78rem',
                  fontWeight: 600,
                  cursor: 'pointer',
                  minHeight: 36,
                  border: category === cat ? '1.5px solid #0284c7' : '1px solid #cbd5e1',
                  background: category === cat ? '#e0f2fe' : '#ffffff',
                  color: category === cat ? '#0369a1' : '#475569',
                }}
              >
                {CATEGORY_LABELS[cat]}
              </button>
            ))}
          </div>

          {/* Optional label + notes */}
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 8 }}>
            <input
              type="text"
              value={docTitle}
              onChange={(e) => setDocTitle(e.target.value)}
              placeholder="Label (e.g. Last week CBC report)"
              style={{
                width: '100%',
                padding: '9px 12px',
                borderRadius: 10,
                border: '1px solid #cbd5e1',
                fontSize: '0.84rem',
                minHeight: 42,
              }}
            />
            <input
              type="text"
              value={docNotes}
              onChange={(e) => setDocNotes(e.target.value)}
              placeholder="Note for doctor (optional)"
              style={{
                width: '100%',
                padding: '9px 12px',
                borderRadius: 10,
                border: '1px solid #cbd5e1',
                fontSize: '0.84rem',
                minHeight: 42,
              }}
            />
          </div>

          {/* Upload / Take Photo triggers */}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
            <input
              ref={fileInputRef}
              type="file"
              accept="image/jpeg,image/png,image/webp,application/pdf"
              style={{ display: 'none' }}
              onChange={(e) => handleFileSelected(e.target.files?.[0] || null)}
            />
            <input
              ref={cameraInputRef}
              type="file"
              accept="image/*"
              capture="environment"
              style={{ display: 'none' }}
              onChange={(e) => handleFileSelected(e.target.files?.[0] || null)}
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
              className="btn btn-primary btn-sm"
              style={{
                flex: '1 1 160px',
                minHeight: 44,
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 7,
              }}
            >
              {uploading ? <Loader2 size={15} className="animate-spin" /> : <Upload size={15} />}
              {uploading ? 'Uploading...' : 'Choose Photo / PDF'}
            </button>
            <button
              type="button"
              disabled={uploading}
              onClick={() => cameraInputRef.current?.click()}
              className="btn btn-secondary btn-sm"
              style={{
                flex: '1 1 140px',
                minHeight: 44,
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 7,
              }}
            >
              <Camera size={15} />
              Take Photo
            </button>
          </div>

          {uploadMsg && (
            <div
              style={{
                padding: '9px 12px',
                borderRadius: 10,
                fontSize: '0.82rem',
                fontWeight: 600,
                display: 'flex',
                alignItems: 'center',
                gap: 7,
                background: uploadMsg.type === 'ok' ? '#f0fdf4' : '#fef2f2',
                color: uploadMsg.type === 'ok' ? '#166534' : '#991b1b',
                border: `1px solid ${uploadMsg.type === 'ok' ? '#bbf7d0' : '#fecaca'}`,
              }}
            >
              {uploadMsg.type === 'ok' ? <CheckCircle2 size={15} /> : <AlertCircle size={15} />}
              <span>{uploadMsg.text}</span>
            </div>
          )}

          {/* Uploaded List */}
          {attachments.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 4 }}>
              <div style={{ fontSize: '0.75rem', fontWeight: 700, color: '#64748b', textTransform: 'uppercase' }}>
                Shared with Doctor ({attachments.length})
              </div>
              {attachments.map((att) => {
                const isImage = (att.mime_type || '').startsWith('image/');
                return (
                  <div
                    key={att.id}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      gap: 10,
                      padding: '10px 12px',
                      borderRadius: 10,
                      border: '1px solid #e2e8f0',
                      background: '#f8fafc',
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flex: 1 }}>
                      {isImage && att.signed_url ? (
                        <img
                          src={att.signed_url}
                          alt={att.title}
                          onClick={() => setPreviewDoc(att)}
                          style={{
                            width: 44,
                            height: 44,
                            objectFit: 'cover',
                            borderRadius: 8,
                            border: '1px solid #cbd5e1',
                            cursor: 'pointer',
                            flexShrink: 0,
                          }}
                        />
                      ) : (
                        <div
                          style={{
                            width: 44,
                            height: 44,
                            borderRadius: 8,
                            background: '#e0f2fe',
                            color: '#0369a1',
                            display: 'grid',
                            placeItems: 'center',
                            flexShrink: 0,
                          }}
                        >
                          <FileText size={20} />
                        </div>
                      )}
                      <div style={{ minWidth: 0 }}>
                        <div
                          style={{
                            fontWeight: 700,
                            fontSize: '0.84rem',
                            color: '#0f172a',
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                          }}
                        >
                          {att.title}
                        </div>
                        <div style={{ fontSize: '0.74rem', color: '#64748b' }}>
                          {CATEGORY_LABELS[att.category] || att.category}
                          {att.notes ? ` · ${att.notes}` : ''}
                        </div>
                      </div>
                    </div>

                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
                      {att.signed_url && (
                        <button
                          type="button"
                          onClick={() => (isImage ? setPreviewDoc(att) : window.open(att.signed_url, '_blank', 'noopener,noreferrer'))}
                          style={{
                            padding: '6px 10px',
                            borderRadius: 8,
                            border: '1px solid #cbd5e1',
                            background: '#ffffff',
                            color: '#0369a1',
                            fontSize: '0.76rem',
                            fontWeight: 600,
                            cursor: 'pointer',
                            display: 'inline-flex',
                            alignItems: 'center',
                            gap: 4,
                            minHeight: 36,
                          }}
                        >
                          <ExternalLink size={13} /> View
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => handleDeleteAttachment(att.id)}
                        aria-label="Remove attachment"
                        style={{
                          padding: 6,
                          borderRadius: 8,
                          border: '1px solid #fecaca',
                          background: '#fff',
                          color: '#dc2626',
                          cursor: 'pointer',
                          minWidth: 36,
                          minHeight: 36,
                          display: 'grid',
                          placeItems: 'center',
                        }}
                      >
                        <Trash2 size={14} />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Tab 2: Concerns, Allergies, Active Meds & Home Vitals */}
      {activeTab === 'concerns' && (
        <form
          onSubmit={handleSaveConcerns}
          style={{ padding: compact ? 14 : 20, display: 'flex', flexDirection: 'column', gap: 12 }}
        >
          <div>
            <label style={{ display: 'block', fontSize: '0.78rem', fontWeight: 700, color: '#334155', marginBottom: 4 }}>
              Main Health Concern / Symptoms *
            </label>
            <textarea
              rows={3}
              value={symptoms}
              onChange={(e) => setSymptoms(e.target.value)}
              placeholder="Describe what you are experiencing (e.g., Fever 101°F since yesterday, dry cough, throat pain)..."
              style={{
                width: '100%',
                padding: '10px 12px',
                borderRadius: 10,
                border: '1px solid #cbd5e1',
                fontSize: '0.86rem',
              }}
            />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
            <div>
              <label style={{ display: 'block', fontSize: '0.76rem', fontWeight: 700, color: '#334155', marginBottom: 4 }}>
                How long? (Duration)
              </label>
              <input
                type="text"
                value={duration}
                onChange={(e) => setDuration(e.target.value)}
                placeholder="e.g. 3 days"
                style={{
                  width: '100%',
                  padding: '9px 12px',
                  borderRadius: 10,
                  border: '1px solid #cbd5e1',
                  fontSize: '0.84rem',
                  minHeight: 42,
                }}
              />
            </div>

            <div>
              <label style={{ display: 'block', fontSize: '0.76rem', fontWeight: 700, color: '#334155', marginBottom: 4 }}>
                Discomfort / Pain Score: <strong>{painScore}/10</strong>
              </label>
              <input
                type="range"
                min={1}
                max={10}
                value={painScore}
                onChange={(e) => setPainScore(Number(e.target.value))}
                style={{ width: '100%', marginTop: 8, accentColor: '#0284c7' }}
              />
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 10 }}>
            <div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.76rem', fontWeight: 700, color: '#334155', marginBottom: 4 }}>
                <Pill size={13} /> Current Medications
              </label>
              <input
                type="text"
                value={activeMedications}
                onChange={(e) => setActiveMedications(e.target.value)}
                placeholder="e.g. Metformin 500mg, Dolo 650"
                style={{
                  width: '100%',
                  padding: '9px 12px',
                  borderRadius: 10,
                  border: '1px solid #cbd5e1',
                  fontSize: '0.84rem',
                  minHeight: 42,
                }}
              />
            </div>
            <div>
              <label style={{ display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.76rem', fontWeight: 700, color: '#334155', marginBottom: 4 }}>
                <AlertCircle size={13} /> Known Allergies
              </label>
              <input
                type="text"
                value={allergies}
                onChange={(e) => setAllergies(e.target.value)}
                placeholder="e.g. Penicillin, Sulfa, None"
                style={{
                  width: '100%',
                  padding: '9px 12px',
                  borderRadius: 10,
                  border: '1px solid #cbd5e1',
                  fontSize: '0.84rem',
                  minHeight: 42,
                }}
              />
            </div>
          </div>

          {/* Optional Home Vitals */}
          <div style={{ background: '#f8fafc', padding: 12, borderRadius: 12, border: '1px solid #e2e8f0' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.75rem', fontWeight: 700, color: '#0369a1', marginBottom: 8, textTransform: 'uppercase' }}>
              <HeartPulse size={14} /> Home Vitals (Optional, if measured)
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(100px, 1fr))', gap: 8 }}>
              <input
                type="text"
                value={temp}
                onChange={(e) => setTemp(e.target.value)}
                placeholder="Temp (99.4°F)"
                style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
              />
              <input
                type="text"
                value={bp}
                onChange={(e) => setBp(e.target.value)}
                placeholder="BP (120/80)"
                style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
              />
              <input
                type="text"
                value={pulse}
                onChange={(e) => setPulse(e.target.value)}
                placeholder="Pulse (78 bpm)"
                style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
              />
              <input
                type="text"
                value={spo2}
                onChange={(e) => setSpo2(e.target.value)}
                placeholder="SpO2 (98%)"
                style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
              />
              <input
                type="text"
                value={sugar}
                onChange={(e) => setSugar(e.target.value)}
                placeholder="Sugar (mg/dL)"
                style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #cbd5e1', fontSize: '0.8rem', background: '#fff' }}
              />
            </div>
          </div>

          {intakeMsg && (
            <div
              style={{
                padding: '9px 12px',
                borderRadius: 10,
                fontSize: '0.82rem',
                fontWeight: 600,
                display: 'flex',
                alignItems: 'center',
                gap: 7,
                background: intakeMsg.type === 'ok' ? '#f0fdf4' : '#fef2f2',
                color: intakeMsg.type === 'ok' ? '#166534' : '#991b1b',
                border: `1px solid ${intakeMsg.type === 'ok' ? '#bbf7d0' : '#fecaca'}`,
              }}
            >
              {intakeMsg.type === 'ok' ? <CheckCircle2 size={15} /> : <AlertCircle size={15} />}
              <span>{intakeMsg.text}</span>
            </div>
          )}

          <button
            type="submit"
            disabled={savingIntake}
            className="btn btn-primary btn-sm"
            style={{ minHeight: 44, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 7 }}
          >
            {savingIntake ? <Loader2 size={15} className="animate-spin" /> : <CheckCircle2 size={15} />}
            {savingIntake ? 'Saving...' : 'Save & Share with Doctor'}
          </button>
        </form>
      )}

      {/* Image Preview Lightbox */}
      {previewDoc && previewDoc.signed_url && (
        <div
          onClick={() => setPreviewDoc(null)}
          style={{
            position: 'fixed',
            inset: 0,
            background: 'rgba(15, 23, 42, 0.85)',
            zIndex: 11000,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 16,
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              background: '#fff',
              borderRadius: 16,
              maxWidth: 720,
              width: '100%',
              maxHeight: '90dvh',
              overflow: 'hidden',
              display: 'flex',
              flexDirection: 'column',
            }}
          >
            <div style={{ padding: '12px 16px', borderBottom: '1px solid #e2e8f0', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong style={{ fontSize: '0.92rem', color: '#0f172a' }}>{previewDoc.title}</strong>
              <button
                type="button"
                onClick={() => setPreviewDoc(null)}
                style={{ background: '#f1f5f9', border: 'none', borderRadius: 8, width: 36, height: 36, display: 'grid', placeItems: 'center', cursor: 'pointer' }}
              >
                <X size={18} />
              </button>
            </div>
            <div style={{ padding: 12, overflow: 'auto', textAlign: 'center', background: '#0f172a' }}>
              <img
                src={previewDoc.signed_url}
                alt={previewDoc.title}
                style={{ maxWidth: '100%', maxHeight: '75dvh', objectFit: 'contain', borderRadius: 8 }}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
