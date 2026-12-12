"use client";

import { useState } from "react";
import { Banner, Button, Card, Field, Modal, Select, TextInput } from "@/components/ui";

interface NurseToolsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

/**
 * Nurse field reference: an IV drip-rate calculator, unchanged in formula from
 * the hand-rolled overlay this replaces. Modal now owns the dialog role, focus trap, Esc and scroll lock
 * that overlay never had.
 */
export default function NurseToolsModal({ isOpen, onClose }: NurseToolsModalProps) {
  const [ivVolume, setIvVolume] = useState("500");
  const [ivHours, setIvHours] = useState("4");
  const [dropFactor, setDropFactor] = useState("20");
  const [calculatedRate, setCalculatedRate] = useState<number | null>(null);

  const calculateIvRate = () => {
    const vol = parseFloat(ivVolume);
    const hrs = parseFloat(ivHours);
    const df = parseFloat(dropFactor);
    if (vol > 0 && hrs > 0) {
      const minutes = hrs * 60;
      const rate = (vol * df) / minutes;
      setCalculatedRate(Math.round(rate));
    }
  };

  return (
    <Modal open={isOpen} onClose={onClose} title="Nurse Clinical Assistant">
      <p className="cm-modal-lede">Field Care Engine</p>

      <section className="cm-modal-section">
        <h3 className="cm-modal-section__title">IV Infusion Drip Rate Calculator</h3>
        <Card>
          <div className="cm-vitals-grid">
            <Field label="Volume (mL)" id="nurse-iv-volume">
              <TextInput type="number" value={ivVolume} onChange={(e) => setIvVolume(e.target.value)} />
            </Field>
            <Field label="Time (Hours)" id="nurse-iv-hours">
              <TextInput type="number" value={ivHours} onChange={(e) => setIvHours(e.target.value)} />
            </Field>
            <Field label="Drop Factor (gtt/mL)" id="nurse-drop-factor">
              <Select value={dropFactor} onChange={(e) => setDropFactor(e.target.value)}>
                <option value="20">20 (Standard Adult)</option>
                <option value="15">15 (Blood Set)</option>
                <option value="60">60 (Micro Drip)</option>
              </Select>
            </Field>
          </div>

          <Button variant="secondary" onClick={calculateIvRate}>Calculate Rate</Button>

          {calculatedRate !== null && (
            <Banner tone="done">
              Required Drip Rate: {calculatedRate} drops/min (gtt/min)
            </Banner>
          )}
        </Card>
      </section>

      <p className="cm-modal-lede">To record a patient&apos;s vitals, use the Bedside Vitals Studio tab.</p>
    </Modal>
  );
}
