"use client";

import { Button, Field, Modal, TextArea, TextInput } from "@/components/ui";

export interface PhysioSessionForm {
  affectedRegion: string;
  side: "left" | "right" | "bilateral" | "central" | "unspecified";
  romMeasuredDeg: string;
  romNormalDeg: string;
  vasPainScore: string;
  mmtGrade: string;
  modalitiesUsed: string[];
  exerciseNotes: string;
  procedureNotes: string;
  cashCollected: boolean;
}

export const PHYSIO_MODALITIES = [
  "TENS",
  "IFT",
  "Ultrasound",
  "Manual Therapy",
  "Kinesio Taping",
  "Cryotherapy",
  "Heat Therapy",
  "Dry Needling",
  "Myofascial Release",
  "Therapeutic Exercise",
] as const;

export const MMT_OPTIONS = ["", "0/5", "1/5", "2/5", "3/5", "4-/5", "4/5", "4+/5", "5/5"] as const;

export function PhysioSessionModal({
  open,
  onClose,
  form,
  onChange,
  onSubmit,
  loading,
  isCashOnVisit = false,
  payableAmount = null,
}: {
  open: boolean;
  onClose: () => void;
  form: PhysioSessionForm;
  onChange: (next: PhysioSessionForm) => void;
  onSubmit: () => void;
  loading: boolean;
  isCashOnVisit?: boolean;
  payableAmount?: number | null;
}) {
  const formattedPayable =
    payableAmount != null && Number.isFinite(payableAmount) && payableAmount > 0
      ? ` (₹${payableAmount.toLocaleString("en-IN", { maximumFractionDigits: 2 })})`
      : "";
  const toggleModality = (mod: string) => {
    const exists = form.modalitiesUsed.includes(mod);
    onChange({
      ...form,
      modalitiesUsed: exists
        ? form.modalitiesUsed.filter((m) => m !== mod)
        : [...form.modalitiesUsed, mod],
    });
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Log physiotherapy session notes & ROM/VAS"
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" onClick={onSubmit} loading={loading}>
            Save notes &amp; complete visit
          </Button>
        </>
      }
    >
      <div className="cm-vitals-grid">
        <Field label="Affected region" id="physio-region" hint="Required (e.g. Right Knee, Lumbar Spine)">
          <TextInput
            value={form.affectedRegion}
            onChange={(e) => onChange({ ...form, affectedRegion: e.target.value })}
            placeholder="e.g. Knee Joint"
            required
          />
        </Field>
        <Field label="Side" id="physio-side">
          <select
            id="physio-side"
            className="cm-input cm-input--select"
            value={form.side}
            onChange={(e) =>
              onChange({
                ...form,
                side: e.target.value as PhysioSessionForm["side"],
              })
            }
          >
            <option value="unspecified">Unspecified</option>
            <option value="left">Left</option>
            <option value="right">Right</option>
            <option value="bilateral">Bilateral</option>
            <option value="central">Central</option>
          </select>
        </Field>
        <Field label="Active ROM (°)" id="physio-rom">
          <TextInput
            type="number"
            min={0}
            max={250}
            value={form.romMeasuredDeg}
            onChange={(e) => onChange({ ...form, romMeasuredDeg: e.target.value })}
            placeholder="e.g. 115"
          />
        </Field>
        <Field label="Reference normal ROM (°)" id="physio-rom-norm">
          <TextInput
            type="number"
            min={0}
            max={250}
            value={form.romNormalDeg}
            onChange={(e) => onChange({ ...form, romNormalDeg: e.target.value })}
            placeholder="e.g. 135"
          />
        </Field>
        <Field label="VAS pain score (0–10)" id="physio-vas">
          <TextInput
            type="number"
            min={0}
            max={10}
            value={form.vasPainScore}
            onChange={(e) => onChange({ ...form, vasPainScore: e.target.value })}
            placeholder="0 to 10"
          />
        </Field>
        <Field label="MMT strength grade" id="physio-mmt">
          <select
            id="physio-mmt"
            className="cm-input cm-input--select"
            value={form.mmtGrade}
            onChange={(e) => onChange({ ...form, mmtGrade: e.target.value })}
          >
            {MMT_OPTIONS.map((g) => (
              <option key={g || "none"} value={g}>
                {g || "Not assessed"}
              </option>
            ))}
          </select>
        </Field>
      </div>

      <fieldset className="cm-sched-fieldset">
        <legend className="cm-sched-fieldset__legend">Modalities used</legend>
        <div className="cm-sched-chips" role="group" aria-label="Modalities used">
          {PHYSIO_MODALITIES.map((mod) => {
            const active = form.modalitiesUsed.includes(mod);
            return (
              <button
                key={mod}
                type="button"
                className="cm-sched-chip"
                aria-pressed={active}
                onClick={() => toggleModality(mod)}
              >
                {mod}
              </button>
            );
          })}
        </div>
      </fieldset>

      <Field label="Home exercises / adherence" id="physio-exercises">
        <TextArea
          rows={2}
          value={form.exerciseNotes}
          onChange={(e) => onChange({ ...form, exerciseNotes: e.target.value })}
          placeholder="Exercises performed and home protocol tolerance…"
        />
      </Field>

      <Field
        label="Session notes & precautions"
        id="physio-notes"
        hint="Persisted to the patient's rehabilitation assessment and doorstep visit log."
      >
        <TextArea
          rows={3}
          value={form.procedureNotes}
          onChange={(e) => onChange({ ...form, procedureNotes: e.target.value })}
          placeholder="Summarize functional progress, gait/mobility observations, and precautions…"
          required
        />
      </Field>

      {isCashOnVisit && (
        <fieldset className="cm-sched-fieldset">
          <legend className="cm-sched-fieldset__legend">Doorstep payment collection</legend>
          <label className="cm-sched-check" htmlFor="physio-cash-collected">
            <input
              id="physio-cash-collected"
              type="checkbox"
              checked={form.cashCollected}
              onChange={(e) => onChange({ ...form, cashCollected: e.target.checked })}
              aria-describedby="physio-cash-collected-hint"
            />
            <span>Cash / UPI collected directly from patient{formattedPayable}</span>
          </label>
          <p className="cm-field__hint" id="physio-cash-collected-hint">
            Check only after receiving payment at the doorstep. Platform commission will be recorded in your receivables ledger.
          </p>
        </fieldset>
      )}
    </Modal>
  );
}
