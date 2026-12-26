"use client";
import { useState, useEffect, useCallback, useMemo } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense } from "react";
import LocationPicker from "../../../components/LocationPicker";
import StateDistrictPicker from "@/components/StateDistrictPicker";
import {
  PaymentModeSelector,
  defaultLiveMethod,
  SelectedPaymentMethod,
  settleBookingPayment,
  usePaymentConfig,
} from "@/components/PaymentModeSelector";
import labTestCatalog from "@/data/lab-test-prices.json";
import healthPackagesCatalog from "@/data/health-packages.json";
import masterCatalog from "@/data/callmedex_master_catalog.json";
import Clinical3DIcon, { type Clinical3DIconName } from "@/components/ui/Clinical3DIcon";
import {
  Stethoscope,
  HeartPulse,
  Package,
  CheckCircle2,
  AlertTriangle,
  MapPin,
  Clock,
  Calendar,
  Building2,
  ArrowRight,
  ShieldCheck,
  Search,
  Star,
  Info,
  Loader2,
} from "lucide-react";

// Nursing care types a nurse can be dispatched for. Mirrors nurses.specializations
// and the dedicated /booking/nurse flow.
const NURSING_SERVICES = [
  { id: "wound_dressing", name: "Wound Dressing", desc: "Post-surgical or injury wound care", duration: "30-60 min" },
  { id: "injection", name: "Injection", desc: "IM, IV or subcutaneous injections", duration: "15-30 min" },
  { id: "iv_infusion", name: "IV Infusion", desc: "IV drip setup and monitoring", duration: "1-3 hours" },
  { id: "post_operative", name: "Post-Op Care", desc: "Post-surgery recovery assistance", duration: "2-4 hours" },
  { id: "catheter_care", name: "Catheter Care", desc: "Urinary catheter management", duration: "30-60 min" },
  { id: "elderly_care", name: "Elderly Care", desc: "Companion care, medication management", duration: "4-8 hours" },
  { id: "pediatric", name: "Pediatric Care", desc: "Infant and child healthcare", duration: "1-4 hours" },
  { id: "general", name: "General Nursing", desc: "Vitals, basic care, assessments", duration: "1-2 hours" },
];

// Helper to look up canonical test details from CallMedex master catalog
function findMasterCatalogItem(idOrName: string) {
  if (!idOrName) return null;
  const lower = idOrName.toLowerCase().trim();
  const allCategories = [
    ...(masterCatalog.lab_tests || []),
    ...(masterCatalog.xrays || []),
    ...(masterCatalog.ultrasounds || []),
    ...(masterCatalog.dopplers || []),
    ...(masterCatalog.cardiology || []),
    ...(masterCatalog.mri || []),
    ...(masterCatalog.ct_scans || []),
  ];
  return (
    allCategories.find(
      (item: any) =>
        item.id?.toLowerCase() === lower || item.name?.toLowerCase() === lower
    ) || null
  );
}

// Standard fallback diagnostic tests if an organization hasn't listed custom items yet
const DEFAULT_DIAGNOSTIC_TESTS = [
  { id: "std-1", name: "Complete Blood Count (CBC)", price: 250, description: "Total RBC, WBC, Hemoglobin & Platelets" },
  { id: "std-2", name: "Lipid Profile (Cholesterol)", price: 400, description: "Total Cholesterol, HDL, LDL, Triglycerides" },
  { id: "std-3", name: "Thyroid Profile (T3/T4/TSH)", price: 350, description: "Comprehensive Thyroid Gland Function" },
  { id: "std-4", name: "HbA1c (Diabetes Monitoring)", price: 350, description: "3-Month Average Blood Glucose Level" },
  { id: "std-5", name: "Liver Function Test (LFT)", price: 450, description: "Bilirubin, SGOT, SGPT, Alkaline Phosphatase" },
  { id: "std-6", name: "Kidney Function Test (KFT)", price: 450, description: "Urea, Creatinine, Uric Acid, Electrolytes" },
  { id: "std-7", name: "Vitamin D & B12 Panel", price: 999, description: "Bone & Nervous System Vitamin Status" },
];

const DEFAULT_DIAGNOSTIC_PACKAGES = [
  { id: "pkg-1", name: "Basic Health Checkup Panel", price: 899, tests: ["CBC", "Fasting Glucose", "Lipid Profile", "KFT"] },
  { id: "pkg-2", name: "Comprehensive Executive Body Checkup", price: 1799, tests: ["CBC", "HbA1c", "Lipid Profile", "Thyroid", "LFT", "KFT", "Vitamin D", "B12", "ECG"] },
];

// ─── Time Slot & Pricing Configuration ────────────────────────────────────
// All slots are standard with regular pricing (no premium slot surcharges).

interface SlotPricing {
  tier: "standard";
  label: string;
  badge: string;
  /** Surcharge added on top of base test prices */
  surcharge: number;
}

function getSlotPricing(_slot: string): SlotPricing {
  return { tier: "standard", label: "Standard", badge: "", surcharge: 0 };
}

// Home sample collection and health packages: 6:00 AM to 11:00 AM, 30-minute
// slots. The backend enforces the same window (bookings.HOME_COLLECTION_WINDOW).
const HOME_COLLECTION_SLOTS = [
  "06:00", "06:30", "07:00", "07:30", "08:00", "08:30", "09:00", "09:30", "10:00", "10:30", "11:00"
];

// Walk-in diagnostic center slots: 7:00 AM to 8:30 PM (every 30 mins)
const WALKIN_CENTRE_SLOTS = (() => {
  const slots: string[] = [];
  for (let h = 7; h <= 20; h++) {
    slots.push(`${h.toString().padStart(2, "0")}:00`);
    slots.push(`${h.toString().padStart(2, "0")}:30`);
  }
  return slots;
})();

// Standard slots for walk-in clinic visits and consultations (8:00 AM to 8:00 PM)
const TIME_SLOTS = (() => {
  const slots: string[] = [];
  for (let h = 8; h <= 19; h++) {
    slots.push(`${h.toString().padStart(2, "0")}:00`);
    slots.push(`${h.toString().padStart(2, "0")}:30`);
  }
  slots.push("20:00");
  return slots;
})();

// Slot times are IST wall-clock wherever the patient is browsing from (an NRI
// booking for family in India still means 6:00 AM in India).
const IST_OFFSET_MIN = 330;
// Notice a doorstep collector needs to reach the patient. Matches the server's
// HOME_COLLECTION_LEAD_MINUTES, which rejects anything sooner.
const HOME_LEAD_MINUTES = 30;

const istNow = () => {
  const d = new Date(Date.now() + IST_OFFSET_MIN * 60000);
  return { date: d.toISOString().slice(0, 10), minutes: d.getUTCHours() * 60 + d.getUTCMinutes() };
};

// True when a slot on `date` has already gone by (or starts within the lead).
const isSlotPast = (date: string, slot: string, leadMinutes: number) => {
  const now = istNow();
  if (date !== now.date) return date < now.date;
  const [h, m] = slot.split(":").map(Number);
  return h * 60 + m < now.minutes + leadMinutes;
};

const formatSlotLabel = (t: string) => {
  const [hStr, mStr] = t.split(":");
  const h = parseInt(hStr);
  const m = mStr;
  if (h === 0) return `12:${m} AM`;
  if (h < 12) return `${h}:${m} AM`;
  if (h === 12) return `12:${m} PM`;
  return `${h - 12}:${m} PM`;
};

function BookingPageContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const typeParam = searchParams.get("type");
  const orgParam = searchParams.get("org");
  const branchParam = searchParams.get("branch");
  const serviceParam = searchParams.get("service");
  const packageParam = searchParams.get("package");
  const priceParam = searchParams.get("price");
  const addonsParam = searchParams.get("addons");
  const planTypeParam = searchParams.get("plan_type");
  const modeParam = searchParams.get("mode"); // "home" | "walkin" — from the diagnostics fulfilment card
  const priorityParam = searchParams.get("priority"); // "urgent" — from the diagnostics "priority slot" checkbox
  const doctorParam = searchParams.get("doctor");
  const nameParam = searchParams.get("name");
  const doctorNameParam = nameParam;
  const doctorSpecParam = searchParams.get("spec");
  const doctorFeeParam = searchParams.get("fee");

  const [step, setStep] = useState(1);
  const [bookingType, setBookingType] = useState(""); // "doctor" | "lab" | "home_doctor" | "home_collection" | "video_consult" | "nurse_visit"
  const isHealthPackageFlow =
    Boolean(packageParam) ||
    searchParams.get("category") === "package" ||
    searchParams.get("type") === "package" ||
    bookingType === "packages";

  const isLabTestFlow =
    Boolean(serviceParam) ||
    Boolean(nameParam) ||
    Boolean(searchParams.get("test")) ||
    modeParam === "home" ||
    modeParam === "walkin" ||
    Boolean(orgParam) ||
    bookingType === "home_collection" ||
    (bookingType === "lab" && !isHealthPackageFlow);
  // Real patient coordinates from the location picker. Dispatch ranks providers
  // by distance from these, so a hardcoded value matched every patient to the
  // same point on the map regardless of where they actually were.
  const [coords, setCoords] = useState<{ lat: number; lng: number } | null>(null);
  const [nursingService, setNursingService] = useState<string>("");
  const [selectedOrg, setSelectedOrg] = useState<any>(null);
  const [selectedBranch, setSelectedBranch] = useState<any>(null);
  const [selectedDoctor, setSelectedDoctor] = useState<any>(null);
  const [selectedTest, setSelectedTest] = useState<any>(null);
  const [selectedTests, setSelectedTests] = useState<any[]>([]); // Multi-select for diagnostics
  const [selectedDate, setSelectedDate] = useState("");
  const [selectedSlot, setSelectedSlot] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [bookedSlots, setBookedSlots] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [fetchingOrgs, setFetchingOrgs] = useState(false);
  const [error, setError] = useState("");
  const [bookingResult, setBookingResult] = useState<any>(null);
  const [labTestSearch, setLabTestSearch] = useState("");
  const [credentialsModalDoc, setCredentialsModalDoc] = useState<any | null>(null);

  // Family member booking ("Who is this for?")
  const [familyMembers, setFamilyMembers] = useState<any[]>([]);
  const [selectedFamilyMember, setSelectedFamilyMember] = useState<any>(null); // null = self
  
  // Real dynamic data state
  const [realOrgs, setRealOrgs] = useState<any[]>([]);
  const [realDoctors, setRealDoctors] = useState<any[]>([]);
  // null = still loading; [] = the doctor has no published slots for that day.
  const [doctorRealSlots, setDoctorRealSlots] = useState<string[] | null>(null);
  const [doctorSlotMeta, setDoctorSlotMeta] = useState<Record<string, { location?: string; location_address?: string; consultation_mode?: string }>>({});
  const [doctorSlotsError, setDoctorSlotsError] = useState(false);
  const [doctorSlotDuration, setDoctorSlotDuration] = useState<number>(10);

  // On-demand dispatch fields
  const [dispatchAddress, setDispatchAddress] = useState("");

  // Lab flow (partner-blind): the patient's State → District, used only to let
  // CallMedex allocate the nearest covering partner server-side — never to let
  // the patient pick a centre. deepLinkedTest is the single test carried over
  // from the diagnostics fulfilment card via ?service=<catalog_id>.
  const [labState, setLabState] = useState("");
  const [labDistrict, setLabDistrict] = useState("");
  const [labLocationDetected, setLabLocationDetected] = useState(false);
  const [deepLinkedTest, setDeepLinkedTest] = useState<any>(null);
  const [deepLinkedLoading, setDeepLinkedLoading] = useState(false);
  const [deepLinkedChecked, setDeepLinkedChecked] = useState(false);
  // Org catalog for lab-with-org: services/packages fetched from
  // /api/providers/{id}/catalog when an org is selected.
  const [orgCatalog, setOrgCatalog] = useState<any>(null);
  const [orgCatalogLoading, setOrgCatalogLoading] = useState(false);
  const payConfig = usePaymentConfig();
  const [paymentMethod, setPaymentMethod] = useState<SelectedPaymentMethod>("test_bypass");

  useEffect(() => {
    if (payConfig.payments_enabled && !payConfig.testing_bypass_enabled) {
      setPaymentMethod(defaultLiveMethod(payConfig));
    } else if (payConfig.testing_bypass_enabled) {
      setPaymentMethod("test_bypass");
    }
  }, [payConfig]);

  // Multi-test toggle helper
  const toggleTest = (test: any) => {
    setSelectedTests((prev) => {
      const exists = prev.find((t) => t.name === test.name);
      if (exists) return prev.filter((t) => t.name !== test.name);
      return [...prev, test];
    });
    setError("");
  };

  // Multi-test total price
  const multiTestTotal = selectedTests.reduce((sum, t) => sum + (t.price || t.base_price || 0), 0);

  // Resolve the single test the patient already saw priced on /diagnostics.
  // This is display-only — which partner actually fulfils it is resolved
  // again, server-side, at booking time (see handleConfirm); the patient
  // never picks or sees a centre here either.
  const targetParam = serviceParam || packageParam;

  const fetchDeepLinkedTest = useCallback(() => {
    if (!targetParam) return;
    setDeepLinkedLoading(true);

    const isWalkin = modeParam === "walkin" || Boolean(orgParam);
    const catalogMatch = findMasterCatalogItem(targetParam) || (nameParam ? { id: targetParam, name: nameParam, price: Number(priceParam) || 0, mrp: undefined, category: "Diagnostic Test" } : null);

    const url = new URL(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/marketplace/fulfilment`);
    url.searchParams.set("catalog_id", targetParam);
    if (labDistrict.trim()) url.searchParams.set("city", labDistrict.trim());
    url.searchParams.set("home", modeParam === "home" ? "true" : "false");

    fetch(url.toString())
      .then((r) => r.json())
      .then((data) => {
        if (data.test && data.fulfilment) {
          const resolvedName = (nameParam && nameParam !== "lab_1") ? nameParam : (catalogMatch?.name || data.test.name);
          // The CallMedex price list wins over a price carried in the URL; a test
          // nobody has priced is not offered rather than quoted at a made-up figure.
          const resolvedPrice = catalogMatch?.price || data.fulfilment.price || Number(priceParam) || 0;
          if (resolvedPrice <= 0) {
            setDeepLinkedTest(null);
            return;
          }
          const test = {
            id: targetParam,
            name: resolvedName,
            price: resolvedPrice,
            description: data.test.preparation || catalogMatch?.category || "",
            catalog_id: targetParam,
            walk_in_required: isWalkin || data.fulfilment.walk_in_required,
            isWalkin,
          };
          setDeepLinkedTest(test);
          setSelectedTests([test]);
        } else if (catalogMatch) {
          const test = {
            id: targetParam,
            name: (nameParam && nameParam !== "lab_1") ? nameParam : catalogMatch.name,
            price: catalogMatch.price || Number(priceParam),
            description: catalogMatch.category || "",
            catalog_id: targetParam,
            walk_in_required: isWalkin,
            isWalkin,
          };
          setDeepLinkedTest(test);
          setSelectedTests([test]);
        } else {
          setDeepLinkedTest(null);
        }
      })
      .catch(() => {
        if (catalogMatch) {
          const test = {
            id: targetParam,
            name: (nameParam && nameParam !== "lab_1") ? nameParam : catalogMatch.name,
            price: catalogMatch.price || Number(priceParam),
            description: catalogMatch.category || "",
            catalog_id: targetParam,
            walk_in_required: isWalkin,
            isWalkin,
          };
          setDeepLinkedTest(test);
          setSelectedTests([test]);
        } else {
          setDeepLinkedTest(null);
        }
      })
      .finally(() => {
        setDeepLinkedLoading(false);
        setDeepLinkedChecked(true);
      });
  }, [targetParam, labDistrict, modeParam, nameParam, priceParam, orgParam]);

  useEffect(() => {
    if (step === 2 && bookingType === "lab" && targetParam && !deepLinkedChecked) {
      fetchDeepLinkedTest();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, bookingType, targetParam, deepLinkedChecked]);

  // Re-check availability when the district changes after the initial check
  useEffect(() => {
    if (targetParam && deepLinkedChecked) fetchDeepLinkedTest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [labDistrict]);

  // Pre-select booking type & organization from URL params
  useEffect(() => {
    if (typeParam === "dental") {
      router.push("/dashboard/patient#dental-directory-section");
      return;
    }
    if (typeParam === "nurse" || typeParam === "nurse_visit") {
      router.push("/booking/nurse");
      return;
    }
    const targetType = typeParam || (doctorParam ? "doctor" : orgParam ? "lab" : serviceParam ? "lab" : packageParam ? "lab" : "");
    if (targetType && !bookingType) {
      const validTypes = ["doctor", "lab", "home_doctor", "home_collection", "video_consult", "nurse_visit"];
      if (validTypes.includes(targetType)) {
        setBookingType(targetType);
        if (doctorParam) {
          const isHomeDoc = targetType === "home_doctor";
          const isVideoDoc = targetType === "video_consult";
          const initFee = Number(doctorFeeParam) || (isHomeDoc ? 1000 : isVideoDoc ? 499 : 500);
          const docObj = {
            id: doctorParam,
            doctor_id: doctorParam,
            name: doctorNameParam || "Doctor",
            specialization: doctorSpecParam || "General Medicine",
            fee: initFee,
            consultation_fee: initFee,
          };
          setSelectedDoctor(docObj);
          if (orgParam) {
            setSelectedOrg({ id: orgParam, isReal: true, name: "Selected Facility" });
          }
          setStep(4);
          fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/providers/doctor/${doctorParam}/presentation`)
            .then((r) => r.json())
            .then((data) => {
              if (data.success && data.doctor) {
                const doc = data.doctor;
                const resolvedFee = Number(doctorFeeParam) || (isHomeDoc
                  ? (doc.home_visit_fee || doc.fees?.home_visit || 1000)
                  : isVideoDoc
                  ? (doc.online_fee || doc.fees?.online || doc.fees?.video || doc.consultation_fee || 499)
                  : (doc.in_person_fee || doc.fees?.in_person || doc.consultation_fee || 500));

                setSelectedDoctor((prev: any) => ({
                  ...(prev || {}),
                  ...doc,
                  id: doctorParam,
                  doctor_id: doctorParam,
                  fee: resolvedFee,
                  consultation_fee: resolvedFee,
                }));
              }
            })
            .catch(() => {});
        } else if (orgParam) {
          // For lab-with-org: set the org and go to step 2 (test selection).
          // The org-services fetch below populates the org name and timings.
          setSelectedOrg({ id: orgParam, isReal: true, name: "Selected Provider" });
          setStep(targetType === "lab" ? 2 : 3);
          if (serviceParam) {
            const catalogMatch = findMasterCatalogItem(serviceParam);
            const resolvedName = (nameParam && nameParam !== "lab_1") ? nameParam : (catalogMatch?.name || serviceParam);
            const resolvedPrice = catalogMatch?.price || Number(priceParam) || 0;
            const singleItem = {
              id: serviceParam,
              name: resolvedName,
              price: resolvedPrice,
              description: catalogMatch?.category || "Diagnostic Test",
              walk_in_required: true,
              isWalkin: true,
            };
            setSelectedTests([singleItem]);
            setDeepLinkedTest(singleItem);
          }
        } else {
          // Lab/diagnostics is partner-blind: there is no centre step to land
          // on, so this goes straight to "Choose Tests" at step 2.
          setStep(2);
          if (serviceParam || nameParam) {
            const targetId = serviceParam || nameParam || "lab_test";
            const catalogMatch = findMasterCatalogItem(targetId);
            const resolvedName = (nameParam && nameParam !== "lab_1") ? nameParam : (catalogMatch?.name || serviceParam || "Diagnostic Test");
            const resolvedPrice = catalogMatch?.price || Number(priceParam) || 0;
            const isWalkin = modeParam === "walkin";
            const singleItem = {
              id: targetId,
              name: resolvedName,
              price: resolvedPrice,
              description: catalogMatch?.category || "Diagnostic Test",
              walk_in_required: isWalkin,
              isWalkin,
            };
            setSelectedTests([singleItem]);
            setDeepLinkedTest(singleItem);
          }
        }
      }
    }
  }, [typeParam, doctorParam, doctorNameParam, doctorSpecParam, doctorFeeParam, orgParam, serviceParam, packageParam, bookingType, router, nameParam, priceParam, modeParam]);

  // Live load presentation details if credentialsModalDoc opens without bio/fee justification
  useEffect(() => {
    if (!credentialsModalDoc) return;
    const docId = credentialsModalDoc.id || credentialsModalDoc.doctor_id;
    if (docId && (!credentialsModalDoc.bio || !credentialsModalDoc.fee_justification)) {
      fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/providers/doctor/${docId}/presentation`)
        .then((r) => r.json())
        .then((data) => {
          if (data.success && data.doctor) {
            setCredentialsModalDoc((prev: any) => ({
              ...prev,
              ...data.doctor,
              bio: data.doctor.bio || prev?.bio,
              fee_justification: data.doctor.fee_justification || prev?.fee_justification,
            }));
          }
        })
        .catch(() => {});
    }
  }, [credentialsModalDoc]);

  // Auto-add package and any 30% discounted add-ons to selectedTests when arriving from /packages page
  useEffect(() => {
    if (packageParam && bookingType === "lab" && step === 2) {
      // Prices come from the published lists (the server prices the booking
      // from the same lists); the URL only says WHAT was picked.
      const pkgRow = (healthPackagesCatalog as any[]).find((p) => p.name === packageParam);
      const pkgPrice = pkgRow
        ? (planTypeParam === "couple" && pkgRow.couple_price ? pkgRow.couple_price : pkgRow.single_price || pkgRow.price)
        : Number(priceParam) || 0;
      const alreadyAdded = selectedTests.some((t) => t.isPackage || t.name === packageParam);
      if (!alreadyAdded) {
        const pkgDisplayName = planTypeParam === "couple" ? `${packageParam} (Couple Plan)` : packageParam;
        const initialItems: any[] = [
          { name: pkgDisplayName, price: pkgPrice, description: "Health Package", isPackage: true },
        ];

        if (addonsParam) {
          try {
            const parsedAddons = JSON.parse(addonsParam);
            if (Array.isArray(parsedAddons)) {
              parsedAddons.forEach((addon: any) => {
                if (addon && addon.name && addon.price !== undefined) {
                  const baseName = String(addon.name).replace(/ \(Add-on 30% OFF\)$/, "");
                  const listed = (labTestCatalog as any[]).find((t) => t.name === baseName);
                  initialItems.push({
                    name: addon.name,
                    // 30% off the listed price — same rounding as the add-on modal and the server.
                    price: listed ? Math.round(listed.price * 0.7) : Number(addon.price) || 0,
                    description: "Add-on Test (30% OFF Applied)",
                    isAddon: true,
                  });
                }
              });
            }
          } catch (e) {
            console.error("Failed to parse addonsParam", e);
          }
        }

        setSelectedTests((prev) => [...prev, ...initialItems]);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [packageParam, addonsParam, planTypeParam, bookingType, step]);

  // Fetch real registered organizations or doctors when step === 2.
  // Lab/diagnostics no longer has a centre-selection step (partner-blind —
  // CallMedex allocates a centre server-side, never shown to the patient),
  // so only the doctor/clinic flow fetches organizations here.
  useEffect(() => {
    if (step === 2) {
      setFetchingOrgs(true);
      if (bookingType === "doctor") {
        const url = `${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/providers/search/organizations?exclude_diagnostic=true`;

        fetch(url)
          .then((r) => r.json())
          .then((data) => {
            if (data.success && data.organizations) {
              setRealOrgs(data.organizations);
            } else {
              setRealOrgs([]);
            }
          })
          .catch((err) => {
            console.error("Failed to fetch registered organizations:", err);
            setRealOrgs([]);
          })
          .finally(() => setFetchingOrgs(false));
      } else if (bookingType === "video_consult" || bookingType === "home_doctor") {
        const docModeParam = bookingType === "video_consult" ? "online" : "home_visit";
        fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/providers/search/doctors?consultation_mode=${docModeParam}`)
          .then((r) => r.json())
          .then((data) => {
            if (data.success && data.doctors) {
              setRealDoctors(data.doctors);
            } else {
              setRealDoctors([]);
            }
          })
          .catch((err) => {
            console.error("Failed to fetch registered doctors:", err);
            setRealDoctors([]);
          })
          .finally(() => setFetchingOrgs(false));
      } else {
        setFetchingOrgs(false);
      }
    }
  }, [step, bookingType]);

  // Fetch services/tests/packages when an organization is selected
  useEffect(() => {
    if (selectedOrg?.id && !selectedOrg.fetchedDetails) {
      fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/bookings/org-services/${selectedOrg.id}`)
        .then((r) => r.json())
        .then((data) => {
          if (data.success && data.data) {
            const orgInfo = data.data.organization || {};
            const svcs = data.data.services || [];
            const pkgs = data.data.packages || [];
            const docs = data.data.doctors || [];
            const tms = data.data.timings || [];

            setSelectedOrg((prev: any) => {
              const brs = data.data.branches || orgInfo.branches || prev?.branches || [];
              if (branchParam && brs.length > 0) {
                const matched = brs.find((b: any) => (b.id === branchParam || b.branch_id === branchParam));
                if (matched) setSelectedBranch(matched);
                else setSelectedBranch(brs[0]);
              } else if (brs.length > 0 && !selectedBranch) {
                setSelectedBranch(brs[0]);
              }
              return {
                ...prev,
                ...orgInfo,
                fetchedDetails: true,
                name: orgInfo.name || prev?.organization_name || prev?.name || "Selected Facility",
                address: orgInfo.address || prev?.address || "",
                city: orgInfo.city || prev?.city || "",
                state: orgInfo.state || prev?.state || "",
                pincode: orgInfo.pincode || prev?.pincode || "",
                operating_hours: orgInfo.operating_hours || prev?.operating_hours || "",
                tests: svcs.length > 0 ? svcs : DEFAULT_DIAGNOSTIC_TESTS,
                packages: pkgs.length > 0 ? pkgs : DEFAULT_DIAGNOSTIC_PACKAGES,
                doctors: docs,
                timings: tms,
                branches: brs,
              };
            });
          } else {
            setSelectedOrg((prev: any) => ({
              ...prev,
              fetchedDetails: true,
              tests: DEFAULT_DIAGNOSTIC_TESTS,
              packages: DEFAULT_DIAGNOSTIC_PACKAGES,
              doctors: [],
              timings: [],
            }));
          }
        })
        .catch(() => {
          setSelectedOrg((prev: any) => ({
            ...prev,
            fetchedDetails: true,
            tests: DEFAULT_DIAGNOSTIC_TESTS,
            packages: DEFAULT_DIAGNOSTIC_PACKAGES,
            doctors: [],
            timings: [],
          }));
        });
    }
  }, [selectedOrg, branchParam]);

  // Fetch the marketplace catalog for lab-with-org: services and packages
  // from the public provider catalog endpoint (keyed by provider_user_id).
  useEffect(() => {
    if (selectedOrg?.id && bookingType === "lab") {
      setOrgCatalogLoading(true);
      fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/providers/${selectedOrg.id}/catalog`)
        .then((r) => r.json())
        .then((data) => {
          if (data.success) {
            setOrgCatalog(data);
          } else {
            setOrgCatalog(null);
          }
        })
        .catch(() => setOrgCatalog(null))
        .finally(() => setOrgCatalogLoading(false));
    }
  }, [selectedOrg?.id, bookingType]);

  // Fetch real OP / Online / Home Visit consultation slots for doctor based on configured availability & slot duration
  useEffect(() => {
    const docId = doctorParam || selectedDoctor?.doctor_user_id || selectedDoctor?.id || selectedDoctor?.doctor_id;
    const isVideoDoc = bookingType === "video_consult" || typeParam === "video_consult";
    const isHomeDoc = bookingType === "home_doctor" || typeParam === "home_doctor";
    const isDoc = bookingType === "doctor" || isHomeDoc || isVideoDoc || typeParam === "doctor" || Boolean(doctorParam);
    if (!docId || !selectedDate || !isDoc) {
      setDoctorRealSlots(null);
      return;
    }
    const mode = isVideoDoc ? "online" : isHomeDoc ? "home_visit" : "in_person";
    const bId = selectedBranch?.id || (typeof selectedBranch === "string" ? selectedBranch : "") || branchParam || "";
    const orgId = selectedOrg?.id || orgParam || "";
    // Facility & branch scoping only applies to physical in-person visits; online/video slots are clinic-agnostic.
    const scope = mode === "in_person" && orgId
      ? `&org_id=${encodeURIComponent(orgId)}${bId && bId !== "undefined" ? `&branch_id=${encodeURIComponent(bId)}` : ""}`
      : (mode === "in_person" && bId && bId !== "main" && bId !== "undefined") ? `&branch_id=${encodeURIComponent(bId)}` : "";
    const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    setDoctorRealSlots(null);
    setDoctorSlotsError(false);
    fetch(`${apiBase}/api/providers/slots?provider_id=${encodeURIComponent(docId)}&target_date=${encodeURIComponent(selectedDate)}&mode=${mode}${scope}`)
      .then((r) => r.json())
      .then((data) => {
        if (!data.success || !Array.isArray(data.slots)) {
          setDoctorSlotsError(true);
          setDoctorRealSlots([]);
          return;
        }
        // Only slots the doctor actually published — an empty list means
        // they do not practise here that day, never "use generic hours".
        const open = data.slots.filter((s: any) => s.is_available !== false);
        setDoctorRealSlots(open.map((s: any) => s.time));
        const metaMap: Record<string, { location?: string; location_address?: string; consultation_mode?: string }> = {};
        open.forEach((s: any) => {
          metaMap[s.time] = {
            location: s.location || "",
            location_address: s.location_address || "",
            consultation_mode: s.consultation_mode || mode,
          };
        });
        setDoctorSlotMeta(metaMap);
        if (data.slots.length >= 2) {
          const [h1, m1] = data.slots[0].time.split(":").map(Number);
          const [h2, m2] = data.slots[1].time.split(":").map(Number);
          const diff = (h2 * 60 + m2) - (h1 * 60 + m1);
          if (diff > 0 && diff <= 60) setDoctorSlotDuration(diff);
        }
      })
      .catch((err) => {
        console.error("[SLOTS FETCH ERROR]", err);
        setDoctorSlotsError(true);
        setDoctorRealSlots([]);
      });
  }, [doctorParam, typeParam, selectedDoctor, selectedDate, bookingType, selectedBranch, branchParam, selectedOrg?.id, orgParam]);

  // Fetch family members when we reach the "Who is this for?" step
  useEffect(() => {
    if (step === 3 && (bookingType === "lab" || bookingType === "home_collection")) {
      const token = localStorage.getItem("token");
      if (!token) return;
      fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/family-members`, {
        headers: { Authorization: `Bearer ${token}` },
      })
        .then((r) => r.json())
        .then((data) => setFamilyMembers(data.members || []))
        .catch(() => setFamilyMembers([]));
    }
  }, [step, bookingType]);

  // Fetch booked slots for the selected provider or home collection area and date so already booked slots are locked
  useEffect(() => {
    const providerId = selectedOrg?.id || selectedDoctor?.id || "";
    const isHomeOrLab = bookingType === "home_collection" || bookingType === "lab" || modeParam === "home";

    if (!selectedDate) {
      setBookedSlots([]);
      return;
    }

    if (!providerId && !isHomeOrLab) {
      setBookedSlots([]);
      return;
    }

    const apiBase = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
    let url = `${apiBase}/api/bookings/booked-slots?date=${encodeURIComponent(selectedDate)}`;
    if (providerId) {
      url += `&provider_id=${encodeURIComponent(providerId)}`;
    }
    if (isHomeOrLab) {
      url += `&service_type=home_collection`;
      const cityVal = (labDistrict || "").trim();
      if (cityVal) {
        url += `&city=${encodeURIComponent(cityVal)}&district=${encodeURIComponent(cityVal)}`;
      }
    }

    fetch(url)
      .then((r) => r.json())
      .then((data) => {
        if (data.success && Array.isArray(data.data?.booked_slots)) {
          setBookedSlots(data.data.booked_slots);
        } else {
          setBookedSlots([]);
        }
      })
      .catch(() => setBookedSlots([]));
  }, [selectedDoctor?.id, selectedOrg?.id, selectedDate, bookingType, labDistrict, modeParam]);

  // Generate dynamic time slots based on organization's configured operating hours
  const getDynamicSlots = (dateStr: string): string[] => {
    const orgTimings = selectedOrg?.timings || [];
    if (!dateStr || orgTimings.length === 0) return TIME_SLOTS; // fallback to static

    const dateObj = new Date(dateStr + "T00:00:00");
    const dayOfWeek = dateObj.getDay(); // 0=Sun, 1=Mon ... 6=Sat

    // Find timing for this day
    const dayTiming = orgTimings.find((t: any) => t.day_of_week === dayOfWeek);
    if (!dayTiming || !dayTiming.is_open) return []; // Org closed on this day

    const openTime = dayTiming.open_time || "08:00";
    const closeTime = dayTiming.close_time || "20:00";
    const openHour = parseInt(openTime.split(":")[0]);
    const openMin = parseInt(openTime.split(":")[1] || "0");
    const closeHour = parseInt(closeTime.split(":")[0]);
    const closeMin = parseInt(closeTime.split(":")[1] || "0");

    const slots: string[] = [];
    let h = openHour;
    let m = openMin >= 30 ? 30 : 0;
    if (openMin > 0 && openMin <= 30) m = 30;

    while (h < closeHour || (h === closeHour && m <= closeMin)) {
      slots.push(`${h.toString().padStart(2, "0")}:${m.toString().padStart(2, "0")}`);
      m += 30;
      if (m >= 60) { m = 0; h += 1; }
    }
    return slots;
  };

  const isDayClosed = (dateStr: string): boolean => {
    const orgTimings = selectedOrg?.timings || [];
    if (orgTimings.length === 0) return false; // No timings configured = assume open
    const dateObj = new Date(dateStr + "T00:00:00");
    const dayOfWeek = dateObj.getDay();
    const dayTiming = orgTimings.find((t: any) => t.day_of_week === dayOfWeek);
    return !dayTiming || !dayTiming.is_open;
  };

  // IST calendar days. The old toISOString() list was the UTC date, so between
  // midnight and 5:30 AM IST "today" was yesterday.
  const dates = Array.from({ length: 7 }, (_, i) => {
    const d = new Date(Date.now() + IST_OFFSET_MIN * 60000);
    d.setUTCDate(d.getUTCDate() + i);
    return {
      label: d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" }),
      value: d.toISOString().split("T")[0],
    };
  });

  // Auto-select first available date when entering step 4 if none selected
  useEffect(() => {
    if (step === 4 && !selectedDate && dates.length > 0) {
      const firstOpen = dates.find((d) => !isDayClosed(d.value)) || dates[0];
      setSelectedDate(firstOpen.value);
    }
  }, [step, selectedDate, dates]);

  const handleConfirm = async () => {
    setLoading(true);
    setError("");
    try {
      const token = localStorage.getItem("token");
      if (!token) {
        setError("You must be logged in to book. Please log in first.");
        setLoading(false);
        return;
      }

      const isDoctorBooking = bookingType === "doctor" || bookingType === "home_doctor" || bookingType === "video_consult" || Boolean(selectedDoctor);
      const docIdVal = selectedDoctor?.doctor_user_id || selectedDoctor?.id || selectedDoctor?.doctor_id;
      const providerId = (isDoctorBooking && docIdVal) ? docIdVal : (selectedOrg?.id || selectedDoctor?.id || "");
      const providerType = isDoctorBooking ? "doctor" : "organization";
      const serviceType =
        bookingType === "doctor" || bookingType === "home_doctor"
          ? "doctor_appointment"
          : bookingType === "home_collection"
          ? "home_collection"
          : bookingType === "video_consult"
          ? "video_consult"
          : bookingType === "nurse_visit"
          ? "nurse_visit"
          : "lab_test";

      const slotKey = `${providerId}|${selectedDate}|${selectedSlot}`;

      // Build notes with facility, branch, doctor, clinic location, home address, and test details
      const pickedSlotMeta = selectedSlot ? doctorSlotMeta[selectedSlot] : undefined;
      const slotLocNote = !selectedOrg && pickedSlotMeta?.location
        ? `Clinic: ${pickedSlotMeta.location}${pickedSlotMeta.location_address ? ` (${pickedSlotMeta.location_address})` : ""} | `
        : "";
      const homeAddrNote = bookingType === "home_doctor" && dispatchAddress.trim()
        ? ` | Home Visit Address: ${dispatchAddress.trim()}`
        : "";
      const branchSuffix = selectedBranch?.name ? ` [Branch: ${selectedBranch.name}${selectedBranch.address ? `, ${selectedBranch.address}` : ""}]` : "";
      const facilityNotes = selectedOrg ? `Facility: ${selectedOrg.name}${branchSuffix}${selectedOrg.address ? ` (${selectedOrg.address})` : (selectedOrg.city ? ` (${selectedOrg.city})` : "")} | ` : "";
      const testNotes =
        selectedTests.length > 0
          ? `Tests: ${selectedTests.map((t) => t.name).join(", ")} | Total: ₹${multiTestTotal}`
          : selectedTest
          ? `Test: ${selectedTest.name}`
          : "";
      const bookingNotes = packageParam
        ? `Package: ${packageParam}`
        : selectedDoctor
        ? `${facilityNotes || slotLocNote}Doctor: ${selectedDoctor.name} (${selectedDoctor.specialization || "OP Specialist"})${homeAddrNote}`
        : testNotes;

      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/bookings`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          provider_id: providerId,
          provider_type: providerType,
          service_type: serviceType,
          slot_id: slotKey,
          facility_id: selectedOrg?.id || undefined,
          branch_id: (selectedBranch?.id && selectedBranch.id !== "main" && selectedBranch.id !== "undefined") ? selectedBranch.id : undefined,
          branch_name: selectedBranch?.name || undefined,
          branch_address: selectedBranch?.address || undefined,
          consultation_mode: bookingType === "home_doctor" ? "home_visit" : (bookingType === "video_consult" ? "online" : "in_person"),
          notes: bookingNotes,
          selected_tests: selectedTests.length > 0 ? selectedTests.map((t) => t.name) : undefined,
          total_price: selectedTests.length > 0 ? multiTestTotal : (packageParam ? (Number(priceParam) || 0) : selectedTest?.price || selectedDoctor?.fee || 0),
          preferred_date: selectedDate,
          // Lab is partner-blind: no centre was chosen (providerId is ""), so
          // the backend resolves the allocation itself from these. catalog_id
          // covers the test carried over from /diagnostics; query is a
          // name-match fallback for tests picked from the generic list below.
          // When an org is explicitly selected, omit these fields — the patient
          // chose a specific centre, so the backend routes to CONFIRMED with
          // provider_id + slot_id (not PENDING_REVIEW).
          // Family member booking: if selected, use their address for dispatch
          family_member_id: selectedFamilyMember?.id || undefined,
          payment_method:
            !payConfig.payments_enabled || paymentMethod === "test_bypass"
              ? "test_bypass"
              : paymentMethod === "cash"
              ? "cash_on_visit"
              : paymentMethod === "merchant_upi_qr"
              ? "merchant_upi_qr"
              : "online",
          // Collection coordinates for phlebotomist dispatch (home collection)
          collection_lat: (coords?.lat && coords.lat !== 0) ? coords.lat : undefined,
          collection_lng: (coords?.lng && coords.lng !== 0) ? coords.lng : undefined,
          collection_address: dispatchAddress?.trim() || undefined,
          ...(bookingType === "lab" && !selectedOrg?.isReal
            ? {
                catalog_id: deepLinkedTest?.catalog_id || serviceParam || packageParam || selectedTests[0]?.catalog_id || "general_lab_test",
                query: deepLinkedTest?.name || serviceParam || packageParam || selectedTests[0]?.name || "Lab Test",
                city: labDistrict.trim() || undefined,
                district: labDistrict.trim() || undefined,
                home: packageParam ? true : modeParam === "home",
              }
            : {}),
        }),
      });

      const data = await res.json();
      if (!res.ok) {
        setError(data.detail || "Booking failed. Please try again.");
        setLoading(false);
        return;
      }

      const bookingId = data?.data?.id || data?.data?.booking?.id;
      // Pay what the server booked (it prices lab items itself), not the page's figure.
      const bookedTotal = Number(data?.data?.total_price);
      const payableAmt = Number.isFinite(bookedTotal) && bookedTotal > 0
        ? bookedTotal
        : selectedTests.length > 0 ? multiTestTotal : (packageParam ? (Number(priceParam) || 0) : selectedTest?.price || selectedDoctor?.fee || 0);
      if (bookingId && payableAmt > 0 && paymentMethod !== "cash" && payConfig.payments_enabled) {
        const payRes = await settleBookingPayment({
          bookingId,
          amount: payableAmt,
          description: `CallMedex Booking (${serviceType})`,
          method: paymentMethod,
          payConfig,
          token,
        });
        if (!payRes.ok) {
          setError(payRes.error || "Payment step did not complete.");
          setLoading(false);
          return;
        }
        if (payRes.redirected) return; // gateway page takes over; /payment/return confirms
        if (payRes.paymentStatus === "qr_submitted_unverified") {
          setBookingResult({
            ...data.data,
            status: payRes.bookingStatus || data.data?.status,
            payment_status: "qr_submitted_unverified",
            utr_number: payRes.utrNumber,
            allow_immediate_access: payRes.allowImmediateAccess,
          });
          setStep(10);
          return;
        }
      }

      setBookingResult(data.data);
      setStep(10); // Success step
    } catch {
      setError("Network error. Please check if the backend server is running on port 8000.");
    } finally {
      setLoading(false);
    }
  };

  // On-demand dispatch for home services
  const handleDispatchNow = async () => {
    setLoading(true);
    setError("");
    try {
      const token = localStorage.getItem("token");
      if (!token) {
        setError("Please log in to request an on-demand visit.");
        setLoading(false);
        return;
      }
      if (!dispatchAddress.trim()) {
        setError("Please enter your full address.");
        setLoading(false);
        return;
      }

      if (!coords) {
        setError("Please set your location — tap “Detect my location” or enter your address above.");
        setLoading(false);
        return;
      }
      const { lat, lng } = coords;

      const providerTypeStr = (bookingType === "home_collection" || bookingType === "lab") ? "phlebotomist" : bookingType === "nurse_visit" ? "nurse" : "doctor";
      const serviceTypeStr =
        bookingType === "home_collection" || bookingType === "lab"
          ? "home_collection"
          : bookingType === "nurse_visit"
          ? nursingService || "general"
          : "doctor_appointment";
      const dispatchNotes =
        selectedTests.length > 0
          ? `Tests: ${selectedTests.map((t) => t.name).join(", ")} | Total: ₹${multiTestTotal}`
          : selectedTest
          ? `Test: ${selectedTest.name}`
          : selectedDoctor
          ? `Doctor: ${selectedDoctor.name}`
          : "";

      let createdBookingId = null;
      try {
        const now = new Date();
        // Format date and time strictly in IST (Asia/Kolkata) — never UTC toISOString()
        const yyyymmdd = new Intl.DateTimeFormat("en-CA", {
          timeZone: "Asia/Kolkata",
          year: "numeric",
          month: "2-digit",
          day: "2-digit",
        }).format(now);
        const hhmm = new Intl.DateTimeFormat("en-GB", {
          timeZone: "Asia/Kolkata",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).format(now);

        const docHomeProviderId = bookingType === "home_doctor" && selectedDoctor
          ? (selectedDoctor.doctor_user_id || selectedDoctor.id || selectedDoctor.doctor_id || "on_demand")
          : "on_demand";
        const dispatchFee = selectedTests.length > 0
          ? multiTestTotal
          : selectedTest?.price || resolvedDocFee || selectedDoctor?.fee || 0;

        const bookingRes = await fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/bookings`, {
          method: "POST",
          headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
          body: JSON.stringify({
            provider_id: docHomeProviderId,
            provider_type: bookingType === "home_doctor" ? "doctor" : providerTypeStr,
            service_type: serviceTypeStr,
            consultation_mode: bookingType === "home_doctor" ? "home_visit" : "in_person",
            slot_id: `${docHomeProviderId}|${yyyymmdd}|${hhmm}`,
            notes: `Urgent On-Demand: ${dispatchNotes}${dispatchAddress ? ` | Home Visit Address: ${dispatchAddress.trim()}` : ""}`,
            selected_tests: selectedTests.length > 0 ? selectedTests.map((t) => t.name) : undefined,
            total_price: dispatchFee,
            collection_address: dispatchAddress.trim(),
            collection_lat: lat,
            collection_lng: lng,
            payment_method:
              !payConfig.payments_enabled || paymentMethod === "test_bypass"
                ? "test_bypass"
                : paymentMethod === "cash"
                ? "cash_on_visit"
                : paymentMethod === "merchant_upi_qr"
                ? "merchant_upi_qr"
                : "online",
          }),
        });
        if (bookingRes.ok) {
          const bData = await bookingRes.json();
          createdBookingId = bData.data?.id;
          const payableDispatch = Number(bData.data?.total_price) || dispatchFee;
          if (createdBookingId && payableDispatch > 0 && paymentMethod !== "cash" && payConfig.payments_enabled) {
            const payRes = await settleBookingPayment({
              bookingId: createdBookingId,
              amount: payableDispatch,
              description: `CallMedex Urgent Visit (${serviceTypeStr})`,
              method: paymentMethod,
              payConfig,
              token,
            });
            if (!payRes.ok) {
              setError(payRes.error || "Payment step did not complete.");
              setLoading(false);
              return;
            }
            if (payRes.redirected) return;
            if (payRes.paymentStatus === "qr_submitted_unverified" && payRes.allowImmediateAccess === false) {
              setBookingResult({
                ...bData.data,
                status: payRes.bookingStatus || "pending_payment",
                payment_status: "qr_submitted_unverified",
                utr_number: payRes.utrNumber,
                allow_immediate_access: false,
              });
              setStep(10);
              setLoading(false);
              return;
            }
          }
        }
      } catch (e) {
        console.warn("Failed to log booking, proceeding with dispatch", e);
      }

      const res = await fetch(`${process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000"}/api/dispatch/request`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({
          patient_lat: lat,
          patient_lng: lng,
          patient_address: dispatchAddress,
          provider_type: providerTypeStr,
          service_subtype: serviceTypeStr,
          notes: dispatchNotes,
          booking_id: createdBookingId,
          priority: isUrgentHomeLab ? "urgent" : "normal",
        }),
      });

      const data = await res.json();
      if (!res.ok) {
        setError(data.detail || "Dispatch request failed. Please try again.");
        setLoading(false);
        return;
      }

      if (data.dispatch_id) {
        localStorage.setItem("activeDispatchId", data.dispatch_id);
      }

      setBookingResult({ ...data, address: dispatchAddress, isDispatch: true });
      setStep(10);
    } catch {
      setError("Network error. Please check if the backend server is running.");
    } finally {
      setLoading(false);
    }
  };

  const isSlotBooked = (time: string) => {
    const providerId = selectedOrg?.id || selectedDoctor?.id || "";
    return (
      bookedSlots.includes(time) ||
      bookedSlots.includes(`${providerId}|${selectedDate}|${time}`)
    );
  };

  const getOrgTypeBadge = (type: string) => {
    const map: Record<string, { label: string; color: string }> = {
      clinic: { label: "Clinic", color: "#3182ce" },
      polyclinic: { label: "Polyclinic", color: "#805ad5" },
      hospital: { label: "Hospital", color: "#e53e3e" },
      diagnostic: { label: "Diagnostic Center", color: "#38a169" },
      laboratory: { label: "Diagnostic Lab", color: "#38a169" },
    };
    const v = map[type] || { label: type, color: "#718096" };
    return <span style={{ fontSize: "0.7rem", backgroundColor: v.color, color: "white", padding: "2px 8px", borderRadius: 4, fontWeight: 600 }}>{v.label}</span>;
  };

  // A lab test booked with the diagnostics page's "🔴 Urgent — priority slot"
  // checkbox for home collection is routed through the same instant-dispatch
  // flow as home_collection, instead of the slot-based Date & Time flow —
  // "urgent" here means a phlebotomist is summoned now, not a faster future
  // slot. Walk-in tests (modeParam !== "home") never trigger this: there is
  // no phlebotomist to dispatch when the patient is visiting the centre.
  const isUrgentHomeLab = bookingType === "lab" && modeParam === "home" && priorityParam === "urgent";
  const isOnDemand = bookingType === "home_collection" || bookingType === "home_doctor" || bookingType === "nurse_visit" || isUrgentHomeLab;
  // ─── Pricing configuration ──────────────────────────────────────────────
  const slotPricing = selectedSlot ? getSlotPricing(selectedSlot) : null;
  const resolvedDocFee = selectedDoctor
    ? (bookingType === "video_consult"
        ? (selectedDoctor.online_fee ?? selectedDoctor.fees?.online ?? selectedDoctor.fee ?? selectedDoctor.consultation_fee)
        : bookingType === "home_doctor"
        ? (selectedDoctor.home_visit_fee ?? selectedDoctor.fees?.home_visit ?? selectedDoctor.fee ?? selectedDoctor.consultation_fee)
        : (selectedDoctor.in_person_fee ?? selectedDoctor.fees?.in_person ?? selectedDoctor.fee ?? selectedDoctor.consultation_fee))
    : 0;
  // Base price: sum of selected tests / doctor fee / package price
  const basePrice = resolvedDocFee || (selectedTests.length > 0 ? multiTestTotal : selectedTest?.price) || (bookingType === "doctor" ? (selectedOrg?.consultation_fee || 300) : 0);
  // Standard pricing across all slots (no premium surcharge)
  const fee = basePrice;

  // Step indicator
  const getSteps = () => {
    if (bookingType === "nurse_visit") return ["Select Service", "Choose Care Type", "Enter Address"];
    if (isOnDemand) return ["Select Service", "Choose Item", "Enter Address"];
    if (bookingType === "video_consult") return ["Select Service", "Choose Doctor", "Date & Time"];
    if (bookingType === "doctor") return ["Select Service", "Find Provider", "Choose Doctor", "Date & Time"];
    // Partner-blind: no centre-selection step. CallMedex allocates the
    // fulfilling partner server-side; the patient only ever picks tests and a
    // preferred date.
    if (bookingType === "lab") return ["Select Service", "Choose Tests", "Who is this for?", "Date & Time"];
    return [];
  };
  const currentStepIdx = step === 10 ? -1 : isOnDemand ? (step <= 2 ? step - 1 : 2) : Math.min(step - 1, getSteps().length - 1);

  // Filtered real organizations
  const filteredRealOrgs = realOrgs.filter((o) => {
    const nameStr = (o.organization_name || o.name || "").toLowerCase();
    const cityStr = (o.city || o.address || "").toLowerCase();
    const queryStr = searchQuery.toLowerCase();
    return nameStr.includes(queryStr) || cityStr.includes(queryStr);
  });

  return (
    <div className="section" style={{ background: "var(--color-gray-50)", minHeight: "80vh" }}>
      <div className="container" style={{ maxWidth: 800 }}>
        <h2 style={{ marginBottom: 4 }}>Book an Appointment</h2>
        <p style={{ color: "var(--color-gray-500)", marginBottom: 24, fontSize: "0.9rem" }}>Search registered doctors, clinics, hospitals, diagnostic centers — book instantly</p>

        {/* Step Progress Indicator */}
        {step !== 10 && getSteps().length > 0 && (
          <div style={{ display: "flex", alignItems: "center", gap: 0, marginBottom: 32, overflowX: "auto", scrollbarWidth: "none", width: "100%", paddingBottom: 6 }}>
            {getSteps().map((label, i) => (
              <div key={i} style={{ display: "flex", alignItems: "center", flex: i < getSteps().length - 1 ? 1 : "none" }}>
                <div style={{ display: "flex", flexDirection: "column", alignItems: "center", minWidth: 60 }}>
                  <div
                    style={{
                      width: 32,
                      height: 32,
                      borderRadius: "50%",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontSize: "0.8rem",
                      fontWeight: 700,
                      backgroundColor: i <= currentStepIdx ? "#1a2b4a" : "#e2e8f0",
                      color: i <= currentStepIdx ? "white" : "#a0aec0",
                      transition: "all 0.3s",
                    }}
                  >
                    {i < currentStepIdx ? "✓" : i + 1}
                  </div>
                  <span style={{ fontSize: "0.65rem", color: i <= currentStepIdx ? "#1a2b4a" : "#a0aec0", fontWeight: i <= currentStepIdx ? 700 : 400, marginTop: 4, textAlign: "center" }}>
                    {label}
                  </span>
                </div>
                {i < getSteps().length - 1 && (
                  <div style={{ flex: 1, height: 2, backgroundColor: i < currentStepIdx ? "#1a2b4a" : "#e2e8f0", transition: "all 0.3s", margin: "0 4px", marginBottom: 16 }} />
                )}
              </div>
            ))}
          </div>
        )}

        {/* Error Banner */}
        {error && (
          <div style={{ padding: "12px 20px", backgroundColor: "#fed7d7", color: "#9b2c2c", borderRadius: 10, marginBottom: 20, fontSize: "0.9rem", fontWeight: 600, display: "flex", alignItems: "center", gap: 8 }}>
            <AlertTriangle size={18} /> {error}
          </div>
        )}

        {/* ─── STEP 1: Choose What To Book ─── */}
        {step === 1 && (
          <div className="card" style={{ padding: 32 }}>
            <div style={{ marginBottom: 20 }}>
              <h3 style={{ fontSize: "1.2rem", margin: "0 0 6px", color: "#1a2b4a", fontWeight: 800 }}>What service would you like to book?</h3>
              <p style={{ margin: 0, fontSize: "0.85rem", color: "#64748b" }}>
                Select a healthcare service to book verified doctors, therapists, diagnostic tests, or emergency care.
              </p>
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 16 }}>
              {[
                {
                  key: "doctor",
                  icon: "stethoscope" as Clinical3DIconName,
                  iconColor: "#0284c7",
                  bgColor: "#f0f9ff",
                  borderColor: "#bae6fd",
                  label: "Doctor Appointment",
                  desc: "Clinic, Polyclinic or Hospital OPD Visit with verified specialists",
                  action: "inline",
                },
                {
                  key: "video_consult",
                  icon: "video" as Clinical3DIconName,
                  iconColor: "#7c3aed",
                  bgColor: "#f5f3ff",
                  borderColor: "#ddd6fe",
                  label: "Instant Video Consult",
                  desc: "Consult top doctors & clinical specialists online via live video room",
                  action: "inline",
                },
                {
                  key: "physiotherapy",
                  icon: "physio" as Clinical3DIconName,
                  iconColor: "#059669",
                  bgColor: "#ecfdf5",
                  borderColor: "#a7f3d0",
                  label: "Physiotherapy & Rehab",
                  desc: "In-Clinic, Tele-Rehab or Home Care by certified physiotherapists",
                  route: "/booking/therapy?role=physiotherapist",
                },
                {
                  key: "dietitian",
                  icon: "dietitian" as Clinical3DIconName,
                  iconColor: "#16a34a",
                  bgColor: "#f0fdf4",
                  borderColor: "#bbf7d0",
                  label: "Diet & Nutritionist",
                  desc: "Personalized diet charts, weight care & medical nutrition therapy",
                  route: "/booking/therapy?role=dietitian",
                },
                {
                  key: "nurse_visit",
                  icon: "nurse" as Clinical3DIconName,
                  iconColor: "#dc2626",
                  bgColor: "#fef2f2",
                  borderColor: "#fecaca",
                  label: "Nurse Home Visit",
                  desc: "Injections, IV drip, wound care, post-op & elderly nursing at home",
                  route: "/booking/nurse",
                },
                {
                  key: "home_doctor",
                  icon: "homecare" as Clinical3DIconName,
                  iconColor: "#d97706",
                  bgColor: "#fffbeb",
                  borderColor: "#fde68a",
                  label: "Doctor Home Visit",
                  desc: "Verified doctor arrives at your doorstep for clinical evaluation",
                  action: "inline",
                },
                {
                  key: "lab",
                  icon: "flask" as Clinical3DIconName,
                  iconColor: "#0891b2",
                  bgColor: "#ecfeff",
                  borderColor: "#a5f3fc",
                  label: "Lab Test / Diagnostics",
                  desc: "Pathology tests & scans allocated to nearest certified partner lab",
                  action: "inline",
                },
                {
                  key: "home_collection",
                  icon: "droplet" as Clinical3DIconName,
                  iconColor: "#e11d48",
                  bgColor: "#fff1f2",
                  borderColor: "#fecdd3",
                  label: "Home Sample Collection",
                  desc: "Phlebotomist collects blood samples at home with cold-chain kit",
                  action: "inline",
                },
                {
                  key: "packages",
                  icon: "box" as Clinical3DIconName,
                  iconColor: "#4f46e5",
                  bgColor: "#eef2ff",
                  borderColor: "#c7d2fe",
                  label: "Health Packages",
                  desc: "Full body checkups & specialized wellness panels with 30% add-on savings",
                  route: "/packages",
                },
                {
                  key: "pharmacy",
                  icon: "pharmacy" as Clinical3DIconName,
                  iconColor: "#0d9488",
                  bgColor: "#f0fdfa",
                  borderColor: "#99f6e4",
                  label: "Order Medicines",
                  desc: "Genuine prescription & OTC medicines delivered to your doorstep",
                  route: "/pharmacy",
                },
                {
                  key: "ambulance",
                  icon: "ambulance" as Clinical3DIconName,
                  iconColor: "#b91c1c",
                  bgColor: "#fef2f2",
                  borderColor: "#fecaca",
                  label: "Emergency Ambulance",
                  desc: "24/7 Rapid Ambulance Dispatch (BLS/ALS with oxygen & paramedics)",
                  route: "/ambulance",
                },
              ].map((opt) => {
                return (
                  <div
                    key={opt.key}
                    style={{
                      padding: 20,
                      borderRadius: 14,
                      border: "2px solid #e2e8f0",
                      cursor: "pointer",
                      transition: "all 0.2s ease",
                      backgroundColor: "white",
                      display: "flex",
                      flexDirection: "column",
                      justifyContent: "space-between",
                    }}
                    onMouseEnter={(e) => {
                      e.currentTarget.style.borderColor = opt.iconColor;
                      e.currentTarget.style.transform = "translateY(-2px)";
                      e.currentTarget.style.boxShadow = "0 8px 24px rgba(0,0,0,0.06)";
                    }}
                    onMouseLeave={(e) => {
                      e.currentTarget.style.borderColor = "#e2e8f0";
                      e.currentTarget.style.transform = "translateY(0)";
                      e.currentTarget.style.boxShadow = "none";
                    }}
                    onClick={() => {
                      if (opt.route) {
                        router.push(opt.route);
                        return;
                      }
                      setBookingType(opt.key);
                      setSelectedOrg(null);
                      setSelectedDoctor(null);
                      setSelectedTest(null);
                      setSelectedTests([]);
                      setError("");
                      setStep(2);
                    }}
                  >
                    <div>
                      <div
                        style={{
                          width: 48,
                          height: 48,
                          borderRadius: 12,
                          backgroundColor: opt.bgColor,
                          border: `1px solid ${opt.borderColor}`,
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          color: opt.iconColor,
                          marginBottom: 12,
                        }}
                      >
                        <Clinical3DIcon name={opt.icon} size={30} glow />
                      </div>
                      <div style={{ fontWeight: 700, color: "#1a2b4a", marginBottom: 6, fontSize: "1rem" }}>{opt.label}</div>
                      <div style={{ fontSize: "0.78rem", color: "#64748b", lineHeight: 1.45 }}>{opt.desc}</div>
                    </div>
                    <div style={{ marginTop: 14, display: "flex", alignItems: "center", gap: 4, fontSize: "0.78rem", fontWeight: 700, color: opt.iconColor }}>
                      Book now <ArrowRight size={14} />
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* ─── STEP 2 (Doctor flow only): Search Registered Organizations ───
             Lab/diagnostics is partner-blind and has no centre-selection step
             — see the "Choose Tests" block below, which is lab's step 2. ─── */}
        {step === 2 && bookingType === "doctor" && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 16, color: "#1a2b4a" }}>
              Find a Clinic, Polyclinic or Hospital
            </h3>

            {/* Search filter input */}
            <input
              type="text"
              placeholder="Search registered hospitals or clinics..."
              className="input-field"
              style={{ marginBottom: 20, width: "100%" }}
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
            />

            {fetchingOrgs ? (
              <div style={{ textAlign: "center", padding: 30, color: "#64748b", display: "flex", alignItems: "center", justifyContent: "center", gap: 8 }}>
                <Loader2 size={18} className="animate-spin" /> Loading registered providers...
              </div>
            ) : filteredRealOrgs.length > 0 ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {filteredRealOrgs.map((org) => {
                  const orgName = org.organization_name || org.name || "Healthcare Facility";
                  const orgTypeVal = org.organization_type || org.type || "diagnostic";
                  const fullAddress = [org.address, org.city, org.district || org.state].filter(Boolean).join(", ");
                  const docsCount = org.doctors_count ?? org.total_doctors ?? 0;
                  const svcsCount = org.services_count ?? 0;

                  return (
                    <div
                      key={org.id}
                      style={{
                        padding: 18,
                        borderRadius: 12,
                        border: selectedOrg?.id === org.id ? "2px solid #0284c7" : "2px solid #e2e8f0",
                        backgroundColor: selectedOrg?.id === org.id ? "#f0f9ff" : "white",
                        cursor: "pointer",
                        transition: "all 0.2s",
                      }}
                      onClick={() => {
                        setSelectedOrg(org);
                        setError("");
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
                        <div>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 4 }}>
                            <h4 style={{ margin: 0, fontSize: "1.05rem", color: "#0f172a", fontWeight: 700 }}>{orgName}</h4>
                            {getOrgTypeBadge(orgTypeVal)}
                            <span style={{ fontSize: "0.72rem", backgroundColor: "#dcfce7", color: "#166534", padding: "2px 8px", borderRadius: 12, fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 4 }}>
                              <CheckCircle2 size={12} /> Registered Facility
                            </span>
                          </div>
                          <p style={{ margin: "4px 0 6px 0", fontSize: "0.85rem", color: "#64748b", display: "flex", alignItems: "center", gap: 4 }}>
                            <MapPin size={13} /> {fullAddress || "Visakhapatnam"}
                          </p>
                          <div style={{ fontSize: "0.78rem", color: "#0284c7", fontWeight: 600 }}>
                            {docsCount} Doctor{docsCount === 1 ? "" : "s"} · {svcsCount} Active Test{svcsCount === 1 ? "" : "s"} / Services
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div style={{ textAlign: "center", padding: 32, backgroundColor: "#f8fafc", borderRadius: 12, border: "1px solid #e2e8f0" }}>
                <p style={{ fontSize: "0.95rem", color: "#475569", margin: "0 0 8px 0", fontWeight: 600 }}>No registered facilities match your search query.</p>
                <p style={{ fontSize: "0.82rem", color: "#94a3b8", margin: 0 }}>Try adjusting your search terms or location filter.</p>
              </div>
            )}

            <div style={{ display: "flex", gap: 12, marginTop: 24 }}>
              <button className="btn btn-secondary" onClick={() => setStep(1)}>← Back</button>
              <button
                className="btn btn-primary"
                style={{ flex: 1, borderRadius: 10 }}
                disabled={!selectedOrg}
                onClick={() => setStep(3)}
              >
                Continue to Doctor Selection →
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 3 (Doctor flow): Select Linked Doctor at Organization ─── */}
        {step === 3 && bookingType === "doctor" && selectedOrg && (
          <div className="card" style={{ padding: 32 }}>
            <div style={{ marginBottom: 16 }}>
              <h3 style={{ fontSize: "1.05rem", margin: 0, color: "#1a2b4a" }}>
                Select Doctor at {selectedOrg.organization_name || selectedOrg.name || "Facility"}
                {selectedBranch?.name && (
                  <span style={{ marginLeft: 8, fontSize: "0.82rem", background: "rgba(2, 132, 199, 0.12)", color: "#0284c7", padding: "2px 10px", borderRadius: 12, fontWeight: 700 }}>
                    {selectedBranch.name}
                  </span>
                )}
              </h3>
              <p style={{ fontSize: "0.82rem", color: "#64748b", margin: "4px 0 0 0", display: "flex", alignItems: "center", gap: 4 }}>
                <MapPin size={13} color="#0284c7" /> {[selectedBranch?.address || selectedOrg.address, selectedBranch?.city || selectedOrg.city, selectedOrg.district].filter(Boolean).join(", ")}
                {selectedBranch?.phone && <span style={{ marginLeft: 6, color: "#0284c7" }}>• 📞 {selectedBranch.phone}</span>}
              </p>
            </div>

            {/* Branch Selector Pill Bar if multi-branch */}
            {selectedOrg.branches && selectedOrg.branches.length > 1 && (
              <div style={{
                background: "rgba(2, 132, 199, 0.05)",
                border: "1px solid rgba(2, 132, 199, 0.18)",
                borderRadius: 12,
                padding: "12px 16px",
                marginBottom: 16,
              }}>
                <div style={{ fontSize: "0.76rem", fontWeight: 700, color: "#0369a1", marginBottom: 8, display: "flex", alignItems: "center", gap: 5 }}>
                  <MapPin size={13} /> Select Branch Location / OP Facility:
                </div>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {selectedOrg.branches.map((b: any) => {
                    const isBSelected = selectedBranch?.id === b.id || selectedBranch?.branch_id === b.id;
                    return (
                      <button
                        key={b.id || b.branch_id}
                        type="button"
                        onClick={() => {
                          setSelectedBranch(b);
                          setSelectedSlot("");
                        }}
                        style={{
                          padding: "6px 14px",
                          borderRadius: 20,
                          fontSize: "0.78rem",
                          fontWeight: 700,
                          cursor: "pointer",
                          border: isBSelected ? "1.5px solid #0284c7" : "1px solid #cbd5e1",
                          background: isBSelected ? "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)" : "#ffffff",
                          color: isBSelected ? "#ffffff" : "#334155",
                          boxShadow: isBSelected ? "0 2px 8px rgba(2, 132, 199, 0.25)" : "none",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 5,
                          transition: "all 0.15s ease",
                        }}
                      >
                        <MapPin size={12} /> {b.name}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {(() => {
              // Only doctors with published walk-in hours at the chosen branch.
              // There used to be a doctor-less "General OPD" choice here that
              // booked against facility hours nobody had promised to staff.
              const branchKey = selectedBranch?.id || selectedBranch?.branch_id || "main";
              const branchDoctors = (selectedOrg.doctors || []).filter(
                (d: any) => Array.isArray(d.assigned_branches) && d.assigned_branches.includes(branchKey)
              );
              const dayNames = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
              const shiftsAtBranch = (d: any) =>
                (d.branch_shifts || []).filter((s: any) => s.branch_id === branchKey);
              const summarise = (shifts: any[]) => {
                const byTime = new Map<string, number[]>();
                shifts.forEach((s) => {
                  const k = `${formatSlotLabel(s.start_time)} – ${formatSlotLabel(s.end_time)}`;
                  byTime.set(k, [...(byTime.get(k) || []), s.day_of_week]);
                });
                return Array.from(byTime.entries()).map(([t, days]) =>
                  `${Array.from(new Set(days)).sort((a, b) => ((a || 7) - (b || 7))).map((d) => dayNames[d] ?? "").join(", ")} · ${t}`
                );
              };
              if (!selectedOrg.fetchedDetails) {
                return (
                  <div style={{ padding: 24, textAlign: "center", color: "#64748b", display: "flex", alignItems: "center", justifyContent: "center", gap: 8 }}>
                    <Loader2 size={18} className="animate-spin" /> Loading doctors at this branch…
                  </div>
                );
              }
              return (
                <>
            <h4 style={{ fontSize: "0.9rem", color: "#475569", marginBottom: 12, marginTop: 20, display: "flex", alignItems: "center", gap: 6 }}>
              <Stethoscope size={16} /> Doctors at this branch ({branchDoctors.length})
            </h4>

            {branchDoctors.length > 0 ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 12, marginBottom: 20 }}>
                {branchDoctors.map((doc: any, i: number) => {
                  const isSelected = selectedDoctor?.id === (doc.doctor_id || doc.id);
                  const shiftLines = summarise(shiftsAtBranch(doc));
                  return (
                    <div
                      key={i}
                      style={{
                        padding: 16,
                        borderRadius: 12,
                        border: isSelected ? "2px solid #0284c7" : "2px solid #e2e8f0",
                        backgroundColor: isSelected ? "#f0f9ff" : "white",
                        cursor: "pointer",
                        transition: "all 0.2s",
                      }}
                      onClick={() => {
                        setSelectedDoctor({
                          id: doc.doctor_id || doc.id,
                          name: doc.name || doc.full_name || "Doctor",
                          specialization: doc.specialization || "Specialist",
                          fee: doc.consultation_fee || 0,
                        });
                        setError("");
                      }}
                    >
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <div>
                          <div style={{ fontWeight: 700, fontSize: "0.98rem", color: "#0f172a" }}>
                            Dr. {doc.name?.replace(/^Dr\.\s*/i, "")}
                          </div>
                          <div style={{ fontSize: "0.82rem", color: "#64748b" }}>
                            {doc.specialization || "General Medicine"}
                          </div>
                          {shiftLines.map((line) => (
                            <div key={line} style={{ fontSize: "0.75rem", color: "#059669", marginTop: 2, display: "flex", alignItems: "center", gap: 4 }}>
                              <Clock size={11} /> {line}
                            </div>
                          ))}
                          <button
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setCredentialsModalDoc(doc);
                            }}
                            style={{
                              background: "none",
                              border: "none",
                              color: "#0284c7",
                              fontSize: "0.74rem",
                              fontWeight: 700,
                              cursor: "pointer",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 4,
                              padding: 0,
                              marginTop: 6,
                            }}
                          >
                            <ShieldCheck size={13} /> View Clinical Credentials &amp; Fee Rationale
                          </button>
                        </div>
                        {doc.consultation_fee > 0 && (
                          <div style={{ fontWeight: 800, color: "#059669", fontSize: "1.05rem" }}>
                            ₹{doc.consultation_fee}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div style={{ padding: 20, backgroundColor: "#f8fafc", borderRadius: 10, border: "1px solid #e2e8f0", color: "#475569", fontSize: "0.88rem", marginBottom: 20, textAlign: "center" }}>
                <strong style={{ display: "block", color: "#0f172a", marginBottom: 4 }}>No doctors are available for this branch</strong>
                {(selectedOrg.branches || []).length > 1
                  ? "Choose another branch above to see its doctors."
                  : "Please choose another facility."}
              </div>
            )}

            <div style={{ display: "flex", gap: 12, marginTop: 24 }}>
              <button className="btn btn-secondary" onClick={() => setStep(2)}>← Back to Facilities</button>
              <button
                className="btn btn-primary"
                style={{ flex: 1, borderRadius: 10 }}
                disabled={!selectedDoctor || !branchDoctors.some((d: any) => (d.doctor_id || d.id) === selectedDoctor?.id)}
                onClick={() => setStep(4)}
              >
                Select Date & Time Slot →
              </button>
            </div>
                </>
              );
            })()}
          </div>
        )}

        {/* ─── STEP 2 (Video & Home Doctor flow): Select Registered Doctor ─── */}
        {step === 2 && (bookingType === "video_consult" || bookingType === "home_doctor") && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 16, color: "#1a2b4a" }}>
              {bookingType === "video_consult" ? "Select Doctor for Online Video Consultation" : "Select Doctor for Home Visit"}
            </h3>

            {fetchingOrgs ? (
              <div style={{ textAlign: "center", padding: 30, color: "#64748b", display: "flex", alignItems: "center", justifyContent: "center", gap: 8 }}>
                <Loader2 size={18} className="animate-spin" /> Loading registered doctors...
              </div>
            ) : realDoctors.length > 0 ? (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {realDoctors.map((doc) => (
                  <div
                    key={doc.id}
                    style={{
                      padding: 16,
                      borderRadius: 12,
                      border: selectedDoctor?.id === doc.id ? "2px solid #0284c7" : "2px solid #e2e8f0",
                      backgroundColor: selectedDoctor?.id === doc.id ? "#f0f9ff" : "white",
                      cursor: "pointer",
                    }}
                    onClick={() => {
                      setSelectedDoctor(doc);
                      setError("");
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <div>
                        <div style={{ fontWeight: 700, fontSize: "1rem", color: "#0f172a" }}>{doc.name}</div>
                        <div style={{ fontSize: "0.82rem", color: "#64748b" }}>{doc.specialization} · {doc.qualification || "MBBS"}</div>
                        <div style={{ fontSize: "0.78rem", color: "#0284c7", marginTop: 4, display: "flex", alignItems: "center", gap: 4 }}>
                          <MapPin size={12} /> {doc.city || "Visakhapatnam"}
                        </div>
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            setCredentialsModalDoc(doc);
                          }}
                          style={{
                            background: "none",
                            border: "none",
                            color: "#0284c7",
                            fontSize: "0.74rem",
                            fontWeight: 700,
                            cursor: "pointer",
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: 0,
                            marginTop: 6,
                          }}
                        >
                          <ShieldCheck size={13} /> View Clinical Credentials &amp; Fee Rationale
                        </button>
                      </div>
                      <div style={{ fontWeight: 800, color: "#059669", fontSize: "1.1rem" }}>
                        ₹{bookingType === "video_consult"
                          ? (doc.online_fee ?? doc.fees?.online ?? doc.consultation_fee ?? 499)
                          : (doc.home_visit_fee ?? doc.fees?.home_visit ?? doc.in_person_fee ?? doc.fees?.in_person ?? doc.fee ?? 499)}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <div style={{ textAlign: "center", padding: 30, color: "#64748b" }}>No registered doctors currently available for this category.</div>
            )}

            <div style={{ display: "flex", gap: 12, marginTop: 24 }}>
              <button className="btn btn-secondary" onClick={() => setStep(1)}>← Back</button>
              <button className="btn btn-primary" style={{ flex: 1, borderRadius: 10 }} disabled={!selectedDoctor} onClick={() => setStep(4)}>
                Select Date & Time Slot →
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 2 (On-Demand Home Collection / Nurse Visit) ─── */}
        {step === 2 && (bookingType === "home_collection" || bookingType === "nurse_visit" || isUrgentHomeLab) && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 16, color: "#1a2b4a" }}>
              {bookingType === "home_collection" || isUrgentHomeLab ? "Select Blood Tests for Home Sample Collection" : "Enter Patient Location for Nurse Home Visit"}
            </h3>

            {bookingType === "nurse_visit" && (
              <>
                <p style={{ fontSize: "0.85rem", color: "#64748b", marginBottom: 16 }}>
                  What care does the patient need? This decides which nurses are notified.
                </p>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10, marginBottom: 22 }}>
                  {NURSING_SERVICES.map((svc) => {
                    const on = nursingService === svc.id;
                    return (
                      <button
                        key={svc.id}
                        onClick={() => setNursingService(svc.id)}
                        style={{
                          textAlign: "left", cursor: "pointer", padding: 14, borderRadius: 10,
                          border: on ? "2px solid #2563eb" : "1px solid #e2e8f0",
                          background: on ? "#eff6ff" : "#fff",
                        }}
                      >
                        <div style={{ color: "#dc2626", marginBottom: 4 }}><HeartPulse size={20} /></div>
                        <div style={{ fontWeight: 700, fontSize: "0.9rem", color: "#1a2b4a", marginTop: 4 }}>{svc.name}</div>
                        <div style={{ fontSize: "0.75rem", color: "#64748b", marginTop: 2 }}>{svc.desc}</div>
                        <div style={{ fontSize: "0.72rem", color: "#94a3b8", marginTop: 4, display: "flex", alignItems: "center", gap: 3 }}>
                          <Clock size={11} /> {svc.duration}
                        </div>
                      </button>
                    );
                  })}
                </div>
              </>
            )}

            {(bookingType === "home_collection" || isUrgentHomeLab) && (
              <>
                <p style={{ fontSize: "0.85rem", color: "#64748b", marginBottom: 16 }}>Select one or multiple tests for instant phlebotomist dispatch to your address.</p>
                <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 20 }}>
                  {DEFAULT_DIAGNOSTIC_TESTS.map((test) => {
                    const isSelected = selectedTests.some((t) => t.name === test.name);
                    return (
                      <div
                        key={test.id}
                        style={{
                          padding: 14,
                          borderRadius: 10,
                          border: isSelected ? "2px solid #0284c7" : "2px solid #e2e8f0",
                          backgroundColor: isSelected ? "#f0f9ff" : "white",
                          cursor: "pointer",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                        }}
                        onClick={() => toggleTest(test)}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                          <input type="checkbox" checked={isSelected} readOnly />
                          <div>
                            <div style={{ fontWeight: 700, color: "#0f172a" }}>{test.name}</div>
                            <div style={{ fontSize: "0.78rem", color: "#64748b" }}>{test.description}</div>
                          </div>
                        </div>
                        <div style={{ fontWeight: 700, color: "#059669" }}>₹{test.price}</div>
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            <div style={{ marginBottom: 20 }}>
              <LocationPicker
                label="Complete Home Address"
                required
                initialAddress={dispatchAddress}
                onLocationSelect={(loc) => {
                  setDispatchAddress(loc.address);
                  setCoords({ lat: loc.lat, lng: loc.lng });
                }}
              />
            </div>

            <div style={{ display: "flex", gap: 12 }}>
              <button className="btn btn-secondary" onClick={() => setStep(1)}>← Back</button>
              <button
                className="btn btn-primary"
                style={{ flex: 1, borderRadius: 10, backgroundColor: "#0284c7" }}
                disabled={
                  !dispatchAddress.trim() ||
                  !coords ||
                  ((bookingType === "home_collection" || isUrgentHomeLab) && selectedTests.length === 0) ||
                  (bookingType === "nurse_visit" && !nursingService)
                }
                onClick={() => setStep(5)}
              >
                Proceed to Instant Dispatch →
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 2 (Lab flow): Choose Tests ───
             Two modes: partner-blind (no org — CallMedex allocates server-side)
             and org-specific (patient picked a centre from the marketplace). */}
        {step === 2 && bookingType === "lab" && !isUrgentHomeLab && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 6, color: "#1a2b4a" }}>
              {isHealthPackageFlow ? "Choose Health Package" : "Choose Your Tests"}
            </h3>

            {selectedOrg?.isReal ? (
              <p style={{ fontSize: "0.82rem", color: "#64748b", marginBottom: 20 }}>
                Booking at <strong>{selectedOrg.organization_name || selectedOrg.name || "Selected Centre"}</strong>.
                {isHealthPackageFlow ? " Pick the health checkup package you need." : " Pick the individual lab tests you need."}
              </p>
            ) : (
              <p style={{ fontSize: "0.82rem", color: "#64748b", marginBottom: 20 }}>
                {isHealthPackageFlow
                  ? "Booked with CallMedex — fixed rates with free home sample collection included. Select your health package."
                  : "Booked with CallMedex — we allocate the right centre internally. Select one or more tests for doorstep collection."}
              </p>
            )}

            {packageParam && (
              <div
                style={{
                  padding: "14px 18px",
                  borderRadius: 12,
                  border: "2px solid #0284c7",
                  background: "#f0f9ff",
                  marginBottom: 20,
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  flexWrap: "wrap",
                  gap: 8,
                }}
              >
                <div>
                  <span style={{ fontWeight: 700, color: "#0f172a", fontSize: "0.95rem", display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <Package size={16} /> Booking Package: {packageParam} {planTypeParam === "couple" ? "(Couple Plan)" : ""}
                  </span>
                  <span style={{ display: "block", fontSize: "0.82rem", color: "#0284c7", marginTop: 2 }}>
                    Fixed CallMedex rate — free home sample collection included
                    {addonsParam && " • Flat 30% OFF applied on all add-on tests"}
                  </span>
                </div>
                <span style={{ fontWeight: 800, color: "#059669", fontSize: "1.1rem" }}>
                  ₹{Number(selectedTests.find((t) => t.isPackage)?.price ?? priceParam ?? 0).toLocaleString("en-IN")}
                </span>
              </div>
            )}

            {/* Location picker: only for partner-blind flow */}
            {!selectedOrg?.isReal && (
              <div style={{ marginBottom: 20 }}>
                <label style={{ fontSize: "0.82rem", fontWeight: 600, color: "#475569", display: "block", marginBottom: 6 }}>
                  Your location — helps us allocate the nearest partner centre
                </label>
                <StateDistrictPicker
                  stateValue={labState}
                  districtValue={labDistrict}
                  detected={labLocationDetected}
                  onChange={(next) => {
                    setLabState(next.state);
                    setLabDistrict(next.district);
                    setLabLocationDetected(next.detected);
                  }}
                />
              </div>
            )}

            {serviceParam && (
              <div style={{ marginBottom: 20 }}>
                {deepLinkedLoading ? (
                  <p style={{ color: "#64748b", fontSize: "0.85rem" }}>Checking availability…</p>
                ) : deepLinkedTest ? (
                  <div style={{ padding: 14, borderRadius: 10, border: "2px solid #0284c7", backgroundColor: "#f0f9ff" }}>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                      <div>
                        <div style={{ fontWeight: 700, color: "#0f172a" }}>{deepLinkedTest.name}</div>
                        <div style={{ fontSize: "0.78rem", color: (deepLinkedTest.isWalkin || modeParam === "walkin" || Boolean(orgParam)) ? "#059669" : "#0284c7", display: "flex", alignItems: "center", gap: 5, marginTop: 3 }}>
                          {(deepLinkedTest.isWalkin || modeParam === "walkin" || Boolean(orgParam)) ? (
                            <>
                              <MapPin size={13} style={{ color: "#059669" }} />
                              <span style={{ fontWeight: 700 }}>Walk-in Test at Centre</span>
                            </>
                          ) : (
                            <>
                              <Clock size={13} />
                              <span>{deepLinkedTest.walk_in_required ? "Walk-in — centre confirmed after booking" : "Home collection available"}</span>
                            </>
                          )}
                        </div>
                      </div>
                      <div style={{ fontWeight: 800, color: "#059669", fontSize: "1.1rem" }}>₹{deepLinkedTest.price}</div>
                    </div>
                  </div>
                ) : (
                  <p style={{ color: "#b91c1c", fontSize: "0.85rem" }}>
                    No CallMedex partner currently covers this test in your area yet — pick another below.
                  </p>
                )}
              </div>
            )}

            {/* Determine which packages and tests to show */}
            {(() => {
              const catalogSvcs = orgCatalog?.services || [];
              const catalogPkgs = orgCatalog?.packages || [];
              const hasOrgCatalog = selectedOrg?.isReal && catalogSvcs.length > 0;

              // Partner-blind: use the full CallMedex fixed-rate catalog
              const fullCatalogPackages = (healthPackagesCatalog as any[]).map((pkg, i) => ({
                id: pkg.id || `hpkg-${i}`,
                name: pkg.name,
                price: pkg.price,
                tests: pkg.tests ? pkg.tests.split(",").map((t: string) => t.trim()) : [],
              }));

              const fullCatalogTests = (labTestCatalog as any[]).map((t, i) => ({
                id: `lt-${i}`,
                name: t.name,
                price: t.price,
                mrp: t.mrp,
                description: t.mrp > t.price ? `MRP ₹${t.mrp} — ${Math.round((1 - t.price / t.mrp) * 100)}% off` : "",
              }));

              const displayPackages = hasOrgCatalog ? catalogPkgs : fullCatalogPackages;
              const allTests = hasOrgCatalog ? catalogSvcs : fullCatalogTests;

              // Filter tests by search query (only for the large catalog)
              const filteredTests = !hasOrgCatalog && labTestSearch.trim()
                ? allTests.filter((t: any) =>
                    t.name.toLowerCase().includes(labTestSearch.trim().toLowerCase()))
                : allTests;

              // Show max 50 tests unless searching
              const displayTests = !hasOrgCatalog && !labTestSearch.trim()
                ? filteredTests.slice(0, 50)
                : filteredTests;

              const isSpecificTestOrWalkin = modeParam === "walkin" || Boolean(orgParam) || Boolean(serviceParam);

              return (
                <>
                  {/* Health Packages are strictly shown ONLY for health package bookings */}
                  {isHealthPackageFlow && (
                    <>
                      <h4 style={{ fontSize: "0.92rem", color: "#805ad5", marginBottom: 10 }}>📦 Health Checkup Packages</h4>
                      <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 20 }}>
                        {displayPackages.length > 0 ? displayPackages.map((pkg: any, i: number) => {
                          const isSelected = selectedTests.some((t) => t.name === pkg.name);
                          return (
                            <div
                              key={pkg.id || i}
                              style={{
                                padding: 14,
                                cursor: "pointer",
                                borderRadius: 10,
                                border: isSelected ? "2px solid #805ad5" : "2px solid #e2e8f0",
                                backgroundColor: isSelected ? "#faf5ff" : "white",
                                transition: "all 0.2s",
                              }}
                              onClick={() => toggleTest(pkg)}
                            >
                              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                                <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                                  <div
                                    style={{
                                      width: 22,
                                      height: 22,
                                      borderRadius: 4,
                                      border: isSelected ? "2px solid #805ad5" : "2px solid #cbd5e0",
                                      backgroundColor: isSelected ? "#805ad5" : "white",
                                      display: "flex",
                                      alignItems: "center",
                                      justifyContent: "center",
                                      fontSize: "0.75rem",
                                      color: "white",
                                      fontWeight: 700,
                                    }}
                                  >
                                    {isSelected ? "✓" : ""}
                                  </div>
                                  <div>
                                    <div style={{ fontWeight: 700, color: "#1a2b4a" }}>{pkg.name}</div>
                                    <div style={{ fontSize: "0.72rem", color: "#718096" }}>
                                      {pkg.tests_included ? pkg.tests_included.join(", ") : pkg.tests?.join(", ") || ""}
                                    </div>
                                  </div>
                                </div>
                                <div style={{ fontWeight: 700, color: "#2f855a" }}>₹{pkg.price || pkg.base_price || 0}</div>
                              </div>
                            </div>
                          );
                        }) : (
                          <p style={{ color: "#94a3b8", fontSize: "0.85rem" }}>No health packages available.</p>
                        )}
                      </div>
                    </>
                  )}

                  {/* Individual Lab Tests are strictly shown ONLY when NOT booking a health package */}
                  {!isHealthPackageFlow && (
                    <>
                      <h4 style={{ fontSize: "0.92rem", color: "#0284c7", marginBottom: 10 }}>
                        {isSpecificTestOrWalkin ? "🔬 Additional Tests (Optional)" : "🔬 Individual Lab Tests"}
                      </h4>

                  {/* Search box for the large catalog */}
                  {!hasOrgCatalog && (
                    <div style={{ marginBottom: 12 }}>
                      <input
                        value={labTestSearch}
                        onChange={(e) => setLabTestSearch(e.target.value)}
                        placeholder="Search from 487+ tests — type CBC, thyroid, vitamin..."
                        style={{
                          width: "100%",
                          padding: "10px 14px",
                          borderRadius: 8,
                          border: "1.5px solid #cbd5e1",
                          fontSize: "0.88rem",
                          boxSizing: "border-box",
                        }}
                      />
                      {labTestSearch.trim() && (
                        <div style={{ fontSize: "0.75rem", color: "#64748b", marginTop: 4 }}>
                          {filteredTests.length} test{filteredTests.length === 1 ? "" : "s"} found
                        </div>
                      )}
                      {!labTestSearch.trim() && (
                        <div style={{ fontSize: "0.75rem", color: "#94a3b8", marginTop: 4 }}>
                          Showing top 50 of {allTests.length} tests — search to find more
                        </div>
                      )}
                    </div>
                  )}

                  <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 20, maxHeight: hasOrgCatalog ? undefined : 400, overflowY: hasOrgCatalog ? undefined : "auto" }}>
                    {displayTests.length > 0 ? displayTests.map((test: any, i: number) => {
                      const isSelected = selectedTests.some((t) => t.name === test.name);
                      const testPrice = test.price || test.base_price || 0;
                      return (
                        <div
                          key={test.id || i}
                          style={{
                            padding: 12,
                            cursor: "pointer",
                            display: "flex",
                            justifyContent: "space-between",
                            alignItems: "center",
                            borderRadius: 10,
                            border: isSelected ? "2px solid #0284c7" : "2px solid #e2e8f0",
                            backgroundColor: isSelected ? "#f0f9ff" : "white",
                            transition: "all 0.2s",
                          }}
                          onClick={() => toggleTest({ ...test, price: testPrice })}
                        >
                          <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                            <div
                              style={{
                                width: 22,
                                height: 22,
                                borderRadius: 4,
                                border: isSelected ? "2px solid #0284c7" : "2px solid #cbd5e0",
                                backgroundColor: isSelected ? "#0284c7" : "white",
                                display: "flex",
                                alignItems: "center",
                                justifyContent: "center",
                                fontSize: "0.75rem",
                                color: "white",
                                fontWeight: 700,
                              }}
                            >
                              {isSelected ? "✓" : ""}
                            </div>
                            <div>
                              <div style={{ fontWeight: 600, color: "#1a2b4a" }}>{test.name}</div>
                              {test.description && <div style={{ fontSize: "0.75rem", color: "#64748b" }}>{test.description}</div>}
                            </div>
                          </div>
                          <div style={{ fontWeight: 700, color: "#2f855a" }}>₹{testPrice}</div>
                        </div>
                      );
                    }) : (
                      <p style={{ color: "#94a3b8", fontSize: "0.85rem" }}>No tests match your search.</p>
                    )}
                  </div>
                </>
              )}
            </>
          );
        })()}

            {/* Total summary */}
            {selectedTests.length > 0 && (
              <div style={{ padding: 16, backgroundColor: "#f0fdf4", borderRadius: 12, border: "1px solid #bbf7d0", marginBottom: 20 }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div>
                    <span style={{ fontWeight: 700, color: "#166534", fontSize: "0.95rem" }}>🛒 Selected {selectedTests.length} Item(s)</span>
                    <div style={{ fontSize: "0.78rem", color: "#15803d", marginTop: 2 }}>
                      {selectedTests.map((t) => t.name).join(", ")}
                    </div>
                  </div>
                  <div style={{ fontSize: "1.3rem", fontWeight: 800, color: "#15803d" }}>₹{multiTestTotal}</div>
                </div>
              </div>
            )}

            <div style={{ display: "flex", gap: 12 }}>
              <button className="btn btn-secondary" onClick={() => { setStep(1); setSelectedTests([]); }}>← Back</button>
              <button className="btn btn-primary" style={{ flex: 1, borderRadius: 10 }} disabled={selectedTests.length === 0} onClick={() => setStep(3)}>
                Who is this for? →
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 3: Who is this for? (Lab / Home Collection) ─── */}
        {step === 3 && (bookingType === "lab" || bookingType === "home_collection") && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 6, color: "#1a2b4a" }}>
              👤 Who is this for?
            </h3>
            <p style={{ fontSize: "0.85rem", color: "#64748b", marginBottom: 20 }}>
              Is this booking for yourself or a family member? The phlebotomist will visit the patient's address.
            </p>

            {/* Self option */}
            <div
              style={{
                padding: 18, borderRadius: 12, cursor: "pointer", marginBottom: 12,
                border: !selectedFamilyMember ? "2px solid #0284c7" : "2px solid #e2e8f0",
                backgroundColor: !selectedFamilyMember ? "#f0f9ff" : "white",
                transition: "all 0.2s",
              }}
              onClick={() => setSelectedFamilyMember(null)}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
                <div style={{
                  width: 44, height: 44, borderRadius: "50%",
                  backgroundColor: !selectedFamilyMember ? "#0284c7" : "#e2e8f0",
                  color: !selectedFamilyMember ? "white" : "#94a3b8",
                  display: "flex", alignItems: "center", justifyContent: "center",
                  fontSize: "1.2rem", fontWeight: 700,
                }}>
                  {!selectedFamilyMember ? "✓" : "👤"}
                </div>
                <div>
                  <div style={{ fontWeight: 700, color: "#0f172a", fontSize: "1rem" }}>Myself</div>
                  <div style={{ fontSize: "0.8rem", color: "#64748b" }}>Phlebotomist visits my address</div>
                </div>
              </div>
            </div>

            {/* Family members list */}
            {familyMembers.length > 0 && (
              <div style={{ marginTop: 20 }}>
                <h4 style={{ fontSize: "0.9rem", color: "#475569", marginBottom: 12 }}>👨‍👩‍👧‍👦 Family Members</h4>
                {familyMembers
                  .filter((m) => !m.is_self)
                  .map((member) => {
                    const isSelected = selectedFamilyMember?.id === member.id;
                    const hasAddress = member.lat || member.address;
                    return (
                      <div
                        key={member.id}
                        style={{
                          padding: 16, borderRadius: 12, cursor: "pointer", marginBottom: 10,
                          border: isSelected ? "2px solid #0284c7" : "2px solid #e2e8f0",
                          backgroundColor: isSelected ? "#f0f9ff" : "white",
                          opacity: hasAddress ? 1 : 0.7,
                          transition: "all 0.2s",
                        }}
                        onClick={() => {
                          setSelectedFamilyMember(member);
                          if (member.address) {
                            setDispatchAddress(member.address);
                          }
                          if (member.lat && member.lng && member.lat !== 0 && member.lng !== 0) {
                            setCoords({ lat: member.lat, lng: member.lng });
                          }
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                          <div style={{
                            width: 40, height: 40, borderRadius: "50%",
                            backgroundColor: isSelected ? "#0284c7" : "#e2e8f0",
                            color: isSelected ? "white" : "#94a3b8",
                            display: "flex", alignItems: "center", justifyContent: "center",
                            fontSize: "1rem", fontWeight: 700,
                          }}>
                            {member.full_name?.charAt(0)?.toUpperCase() || "?"}
                          </div>
                          <div style={{ flex: 1 }}>
                            <div style={{ fontWeight: 700, color: "#0f172a" }}>
                              {member.full_name}
                              <span style={{ fontSize: "0.72rem", color: "#64748b", marginLeft: 8, fontWeight: 400 }}>
                                ({member.relationship || "Family"})
                              </span>
                            </div>
                            {member.address && (
                              <div style={{ fontSize: "0.78rem", color: "#64748b", marginTop: 2 }}>
                                📍 {member.address}{member.city ? `, ${member.city}` : ""}
                              </div>
                            )}
                            {!hasAddress && (
                              <div style={{ fontSize: "0.72rem", color: "#e53e3e", marginTop: 2 }}>
                                ⚠️ No address set — will use your address
                              </div>
                            )}
                          </div>
                          <div style={{
                            width: 22, height: 22, borderRadius: "50%",
                            border: isSelected ? "2px solid #0284c7" : "2px solid #cbd5e1",
                            backgroundColor: isSelected ? "#0284c7" : "white",
                            display: "flex", alignItems: "center", justifyContent: "center",
                            color: "white", fontSize: "0.7rem", fontWeight: 700,
                          }}>
                            {isSelected ? "✓" : ""}
                          </div>
                        </div>
                      </div>
                    );
                  })}
              </div>
            )}

            {/* ── Location for home collection ── */}
            {bookingType === "lab" && (modeParam === "home" || packageParam) && (
              <div style={{ marginTop: 20, marginBottom: 16 }}>
                <LocationPicker
                  label="📍 Collection Address"
                  required
                  initialAddress={dispatchAddress}
                  onLocationSelect={(loc) => {
                    setDispatchAddress(loc.address);
                    if (loc.lat && loc.lng && loc.lat !== 0 && loc.lng !== 0) {
                      setCoords({ lat: loc.lat, lng: loc.lng });
                    }
                  }}
                />
              </div>
            )}

            <div style={{ display: "flex", gap: 12, marginTop: 24 }}>
              <button className="btn btn-secondary" onClick={() => setStep(2)}>← Back to Tests</button>
              <button className="btn btn-primary" style={{ flex: 1, borderRadius: 10 }} onClick={() => setStep(4)}>
                Select Date & Time →
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 4: Select Preferred Date & Time Slot ─── */}
        {step === 4 && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 16, color: "#1a2b4a" }}>
              Select Preferred Date & Time Slot
            </h3>

            {/* Facility & Branch Practice Location Banner */}
            {selectedOrg && (
              <div style={{
                background: "linear-gradient(135deg, rgba(2, 132, 199, 0.08) 0%, rgba(10, 25, 47, 0.03) 100%)",
                border: "1px solid rgba(2, 132, 199, 0.2)",
                borderRadius: 14,
                padding: "14px 18px",
                marginBottom: 20,
              }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", flexWrap: "wrap", gap: 10 }}>
                  <div>
                    <div style={{ fontSize: "0.72rem", fontWeight: 700, color: "#0284c7", textTransform: "uppercase", letterSpacing: "0.5px" }}>
                      Healthcare Facility &amp; Practice Location
                    </div>
                    <div style={{ fontWeight: 800, fontSize: "1.05rem", color: "#0a192f", display: "flex", alignItems: "center", gap: 6, marginTop: 2 }}>
                      <Building2 size={16} color="#0284c7" /> {selectedOrg.organization_name || selectedOrg.name}
                      {selectedBranch?.name && (
                        <span style={{ fontSize: "0.82rem", background: "rgba(2, 132, 199, 0.15)", color: "#0369a1", padding: "2px 10px", borderRadius: 20, fontWeight: 700 }}>
                          {selectedBranch.name}
                        </span>
                      )}
                    </div>
                    <div style={{ fontSize: "0.82rem", color: "#475569", marginTop: 4, display: "flex", alignItems: "center", gap: 5 }}>
                      <MapPin size={13} color="#0284c7" />
                      {[selectedBranch?.address || selectedOrg.address, selectedBranch?.city || selectedOrg.city, selectedOrg.district].filter(Boolean).join(", ")}
                      {selectedBranch?.phone && <span style={{ marginLeft: 4, color: "#0284c7" }}>• 📞 {selectedBranch.phone}</span>}
                    </div>
                  </div>
                  {selectedDoctor && (
                    <div style={{ background: "#ffffff", padding: "8px 14px", borderRadius: 10, border: "1px solid #e2e8f0", boxShadow: "0 1px 3px rgba(0,0,0,0.04)" }}>
                      <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 600 }}>Practicing Doctor</div>
                      <div style={{ fontWeight: 700, fontSize: "0.92rem", color: "#0a192f" }}>Dr. {selectedDoctor.name?.replace(/^Dr\.\s*/i, "")}</div>
                      <div style={{ fontSize: "0.76rem", color: "#059669", fontWeight: 600 }}>{selectedDoctor.specialization || "OP Specialist"}</div>
                    </div>
                  )}
                </div>

                {/* Branch Switcher Pill Bar if Org has multiple branches */}
                {selectedOrg.branches && selectedOrg.branches.length > 1 && (
                  <div style={{ borderTop: "1px dashed rgba(2, 132, 199, 0.2)", paddingTop: 10, marginTop: 10 }}>
                    <div style={{ fontSize: "0.74rem", fontWeight: 700, color: "#334155", marginBottom: 6, display: "flex", alignItems: "center", gap: 5 }}>
                      <span>Switch Facility Branch:</span>
                    </div>
                    <div style={{ display: "flex", gap: 8, overflowX: "auto", paddingBottom: 2 }}>
                      {selectedOrg.branches.map((b: any) => {
                        const isBSelected = selectedBranch?.id === b.id || selectedBranch?.branch_id === b.id;
                        return (
                          <button
                            key={b.id || b.branch_id}
                            type="button"
                            onClick={() => {
                              setSelectedBranch(b);
                              setSelectedSlot("");
                            }}
                            style={{
                              padding: "5px 12px",
                              borderRadius: 20,
                              fontSize: "0.76rem",
                              fontWeight: 700,
                              cursor: "pointer",
                              border: isBSelected ? "1.5px solid #0284c7" : "1px solid #cbd5e1",
                              background: isBSelected ? "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)" : "#ffffff",
                              color: isBSelected ? "#ffffff" : "#334155",
                              boxShadow: isBSelected ? "0 2px 8px rgba(2, 132, 199, 0.25)" : "none",
                              display: "inline-flex",
                              alignItems: "center",
                              gap: 5,
                              whiteSpace: "nowrap",
                              transition: "all 0.15s ease",
                            }}
                          >
                            <MapPin size={12} /> {b.name}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            )}

            {/* Date picker */}
            <div style={{ display: "flex", gap: 10, marginBottom: 24, overflowX: "auto", paddingBottom: 6 }}>
              {dates.map((d) => {
                const parts = d.label.split(" ");
                const dayOfWeek = parts[0]?.replace(",", "");
                const dayNum = parts[parts.length - 1];
                const month = parts.length >= 3 ? parts[1]?.replace(",", "") : "";
                const isToday = d.value === dates[0].value;
                const isSelected = selectedDate === d.value;
                const closed = isDayClosed(d.value);
                return (
                  <div
                    key={d.value}
                    style={{
                      padding: "12px 16px",
                      borderRadius: 14,
                      textAlign: "center",
                      cursor: closed ? "not-allowed" : "pointer",
                      minWidth: 78,
                      border: isSelected
                        ? "1.5px solid rgba(2, 132, 199, 0.9)"
                        : closed
                        ? "1px solid rgba(254, 202, 202, 0.8)"
                        : "1px solid rgba(2, 132, 199, 0.16)",
                      background: isSelected
                        ? "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)"
                        : closed
                        ? "rgba(254, 242, 242, 0.7)"
                        : "rgba(255, 255, 255, 0.85)",
                      backdropFilter: "blur(12px)",
                      WebkitBackdropFilter: "blur(12px)",
                      color: isSelected ? "#ffffff" : closed ? "#dc2626" : "var(--cm-navy, #0f172a)",
                      opacity: closed ? 0.55 : 1,
                      transition: "all 0.2s cubic-bezier(0.16, 1, 0.3, 1)",
                      boxShadow: isSelected
                        ? "0 8px 24px -4px rgba(2, 132, 199, 0.45), inset 0 1px 1px rgba(255, 255, 255, 0.4)"
                        : "0 2px 8px rgba(2, 132, 199, 0.04), inset 0 1px 0 rgba(255, 255, 255, 0.9)",
                    }}
                    onClick={() => {
                      if (!closed) {
                        setSelectedDate(d.value);
                        setSelectedSlot("");
                        setError("");
                      }
                    }}
                  >
                    <div style={{ fontSize: "0.72rem", opacity: isSelected ? 0.9 : 0.7, fontWeight: 700, textTransform: "uppercase", letterSpacing: "0.5px" }}>{dayOfWeek}</div>
                    <div style={{ fontWeight: 800, fontSize: "1.35rem", margin: "2px 0", lineHeight: 1.15 }}>{dayNum}</div>
                    <div style={{ fontSize: "0.68rem", opacity: isSelected ? 0.9 : 0.75, fontWeight: 600 }}>{closed ? "Closed" : isToday ? "Today" : month}</div>
                  </div>
                );
              })}
            </div>

            {/* ── Time Slot Picker (all booking types) ── */}
            {selectedDate && (() => {
              const closed = isDayClosed(selectedDate);
              const isDoctorBooking = bookingType === "doctor" || bookingType === "home_doctor" || bookingType === "video_consult" || Boolean(selectedDoctor);
              const isDoctorVideo = bookingType === "video_consult" || typeParam === "video_consult";
              const isDoctorWalkin = isDoctorBooking && !isDoctorVideo && (modeParam === "walkin" || Boolean(selectedOrg?.id) || Boolean(orgParam));
              const isWalkin = (modeParam === "walkin" || Boolean(orgParam) || Boolean(selectedOrg?.id)) && !isDoctorBooking;
              const isHomeCollection = 
                !isWalkin && !isDoctorBooking && (
                  bookingType === "home_collection" || 
                  modeParam === "home" || 
                  (bookingType === "lab" && !selectedOrg?.id) ||
                  Boolean(packageParam)
                );

              // Doctor consultations offer only the slots the doctor published
              // (at this branch, for a walk-in). The old fallback to facility
              // hours or a generic 8 AM–8 PM grid let patients book times no
              // doctor was working. Home collection is 6:00–11:00 AM.
              // Lab walk-ins use org operating hours or WALKIN_CENTRE_SLOTS.
              if (isDoctorBooking && !selectedDoctor && !doctorParam) {
                return (
                  <div style={{ padding: 24, backgroundColor: "#f8fafc", borderRadius: 14, border: "1px solid #e2e8f0", textAlign: "center", marginBottom: 20 }}>
                    <h4 style={{ color: "#0f172a", marginBottom: 4 }}>No doctors are available for this branch</h4>
                    <p style={{ color: "#64748b", fontSize: "0.85rem", margin: 0 }}>Go back and choose another branch or facility.</p>
                  </div>
                );
              }
              if (isDoctorBooking && doctorRealSlots === null) {
                return (
                  <div style={{ padding: 24, textAlign: "center", color: "#64748b", display: "flex", alignItems: "center", justifyContent: "center", gap: 8, marginBottom: 20 }}>
                    <Loader2 size={18} className="animate-spin" /> Loading the doctor&apos;s available slots…
                  </div>
                );
              }
              const allSlots = isDoctorBooking
                ? (doctorRealSlots || [])
                : (isHomeCollection
                    ? HOME_COLLECTION_SLOTS
                    : (selectedOrg?.timings?.length > 0
                        ? getDynamicSlots(selectedDate)
                        : (isWalkin ? WALKIN_CENTRE_SLOTS : TIME_SLOTS)));
              // Today's slots that have already gone by are not offered at all
              // (doorstep collection also needs HOME_LEAD_MINUTES of notice).
              const dynamicSlots = allSlots.filter(
                (t: string) => !isSlotPast(selectedDate, t, isHomeCollection ? HOME_LEAD_MINUTES : 0)
              );

              if (closed) {
                return (
                  <div style={{ padding: 24, backgroundColor: "#fef2f2", borderRadius: 14, border: "1px solid #fecaca", textAlign: "center", marginBottom: 20 }}>
                    <div style={{ fontSize: "2rem", marginBottom: 8 }}>🚫</div>
                    <h4 style={{ color: "#991b1b", marginBottom: 4 }}>Facility Closed on This Day</h4>
                    <p style={{ color: "#b91c1c", fontSize: "0.85rem" }}>This facility is not open on this day. Please select a different date.</p>
                  </div>
                );
              }

              if (dynamicSlots.length === 0) {
                return (
                  <div style={{ padding: 24, backgroundColor: "#fffbeb", borderRadius: 14, border: "1px solid #fde68a", textAlign: "center", marginBottom: 20 }}>
                    <h4 style={{ color: "#92400e", marginBottom: 4 }}>
                      {isDoctorBooking && doctorSlotsError ? "Could not load slots" : "No time slots available"}
                    </h4>
                    <p style={{ color: "#a16207", fontSize: "0.85rem", margin: 0 }}>
                      {isDoctorBooking && doctorSlotsError
                        ? "Please check your connection and pick the date again."
                        : isDoctorBooking
                        ? `${selectedDoctor?.name ? `Dr. ${String(selectedDoctor.name).replace(/^Dr\.?\s*/i, "")}` : "The doctor"} has no open ${isDoctorVideo ? "online video " : ""}slots${selectedBranch?.name && !isDoctorVideo ? ` at ${selectedBranch.name}` : ""} on this date. Please select a different date.`
                        : "No available slots for this date. Please select a different date."}
                    </p>
                    {selectedDate === dates[0]?.value && dates[1] && (
                      <button
                        type="button"
                        onClick={() => { setSelectedDate(dates[1].value); setSelectedSlot(""); }}
                        style={{
                          marginTop: 12,
                          padding: "8px 16px",
                          borderRadius: 8,
                          border: "1px solid #d97706",
                          background: "#ffffff",
                          color: "#b45309",
                          fontWeight: 700,
                          fontSize: "0.82rem",
                          cursor: "pointer",
                        }}
                      >
                        Check Tomorrow ({dates[1].label}) →
                      </button>
                    )}
                    {bookingType === "home_doctor" && (
                      <div style={{ marginTop: 12 }}>
                        <button
                          type="button"
                          onClick={() => setStep(5)}
                          style={{
                            padding: "9px 18px",
                            borderRadius: 8,
                            border: "none",
                            background: "#059669",
                            color: "#ffffff",
                            fontWeight: 700,
                            fontSize: "0.82rem",
                            cursor: "pointer",
                          }}
                        >
                          Request On-Demand Doctor Home Visit Today →
                        </button>
                      </div>
                    )}
                  </div>
                );
              }

              // Categorise slots: For home collection, all slots are morning fasting/collection slots (06:00 - 11:00).
              const morningSlots = dynamicSlots.filter((t) => {
                const hour = parseInt(t.split(":")[0], 10);
                return hour < 12;
              });
              const afternoonEveningSlots = isHomeCollection ? [] : dynamicSlots.filter((t) => {
                const hour = parseInt(t.split(":")[0], 10);
                return hour >= 12;
              });

              return (
                <>
                  {/* Online Video Consultation Banner */}
                  {isDoctorVideo && (
                    <div style={{
                      padding: "14px 18px",
                      backgroundColor: "rgba(239, 246, 255, 0.9)",
                      border: "1.5px solid #bfdbfe",
                      borderRadius: 14,
                      marginBottom: 20,
                      display: "flex",
                      alignItems: "flex-start",
                      gap: 12,
                      fontSize: "0.85rem",
                      color: "#1e40af",
                    }}>
                      <Stethoscope size={20} style={{ color: "#0284c7", flexShrink: 0, marginTop: 2 }} />
                      <div style={{ flex: 1 }}>
                        <div style={{ fontWeight: 800, fontSize: "0.95rem", color: "#1e3a8a", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <span>Online Video Consultation (Encrypted HD)</span>
                          <span style={{ fontSize: "0.72rem", padding: "2px 8px", borderRadius: 999, background: "#dbeafe", color: "#1d4ed8", fontWeight: 700 }}>
                            {doctorSlotDuration}m Video Slots
                          </span>
                        </div>
                        <div style={{ fontSize: "0.8rem", color: "#1e40af", marginTop: 4 }}>
                          Consulting Specialist: <strong>{selectedDoctor?.name || "Specialist Doctor"}</strong> ({selectedDoctor?.specialization || "Teleconsultation"})
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Doorstep Home Visit Address Banner (Doctor Home Visit) */}
                  {bookingType === "home_doctor" && (
                    <div style={{
                      padding: "16px 18px",
                      backgroundColor: "rgba(255, 251, 235, 0.92)",
                      border: "1.5px solid #fde68a",
                      borderRadius: 14,
                      marginBottom: 20,
                    }}>
                      <div style={{ fontWeight: 800, fontSize: "0.95rem", color: "#92400e", marginBottom: 4 }}>
                        Doorstep Home Visit — {selectedDoctor?.name || "Specialist Doctor"}
                      </div>
                      <p style={{ fontSize: "0.8rem", color: "#a16207", margin: "0 0 12px 0" }}>
                        Enter the exact home address where the doctor should visit you.
                      </p>
                      <LocationPicker
                        label="Complete Patient Home Address"
                        required
                        initialAddress={dispatchAddress}
                        onLocationSelect={(loc) => {
                          setDispatchAddress(loc.address);
                          setCoords({ lat: loc.lat, lng: loc.lng });
                          setError("");
                        }}
                      />
                    </div>
                  )}

                  {/* Doctor Walk-in OP Clinical Facility Banner */}
                  {(isDoctorWalkin || (isDoctorBooking && !isDoctorVideo && bookingType !== "home_doctor")) && (() => {
                    const firstSlotLoc = Object.values(doctorSlotMeta).find((m) => m.location);
                    const pickedLoc = selectedSlot ? doctorSlotMeta[selectedSlot] : firstSlotLoc;
                    const displayClinic = selectedOrg?.name || selectedOrg?.organization_name || pickedLoc?.location || "Doctor's Registered Clinic";
                    const displayAddr = selectedOrg?.address || selectedOrg?.full_address || pickedLoc?.location_address || selectedOrg?.city || "";
                    return (
                    <div style={{
                      padding: "14px 18px",
                      backgroundColor: "rgba(239, 246, 255, 0.9)",
                      border: "1.5px solid #bfdbfe",
                      borderRadius: 14,
                      marginBottom: 20,
                      display: "flex",
                      alignItems: "flex-start",
                      gap: 12,
                      fontSize: "0.85rem",
                      color: "#1e40af",
                      backdropFilter: "blur(12px)",
                    }}>
                      <Building2 size={20} style={{ color: "#2563eb", flexShrink: 0, marginTop: 2 }} />
                      <div style={{ flex: 1 }}>
                        <div style={{ fontWeight: 800, fontSize: "0.95rem", color: "#1e3a8a", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <span>In-Person OP Consultation at Facility</span>
                          <span style={{ fontSize: "0.72rem", padding: "2px 8px", borderRadius: 999, background: "#dbeafe", color: "#1d4ed8", fontWeight: 700 }}>
                            {doctorSlotDuration}m OP Slots
                          </span>
                        </div>
                        <div style={{ fontSize: "0.82rem", color: "#1e40af", marginTop: 4, fontWeight: 600 }}>
                          {displayClinic}
                          {displayAddr ? ` • ${displayAddr}` : ""}
                        </div>
                        <div style={{ fontSize: "0.78rem", color: "#3b82f6", marginTop: 4 }}>
                          Consulting Specialist: <strong>{selectedDoctor?.name || "Specialist Doctor"}</strong> ({selectedDoctor?.specialization || "Clinical Physician"})
                        </div>
                      </div>
                    </div>
                    );
                  })()}

                  {/* Diagnostic Centre Walk-in Banner (strictly for lab/test walkins) */}
                  {isWalkin && (
                    <div style={{
                      padding: "12px 16px",
                      backgroundColor: "#f0fdf4",
                      border: "1px solid #bbf7d0",
                      borderRadius: 12,
                      marginBottom: 20,
                      display: "flex",
                      alignItems: "center",
                      gap: 10,
                      fontSize: "0.85rem",
                      color: "#166534",
                    }}>
                      <MapPin size={18} style={{ color: "#16a34a", flexShrink: 0 }} />
                      <div>
                        <div style={{ fontWeight: 700 }}>Diagnostic Centre Walk-in Hours: 7:00 AM – 8:30 PM</div>
                        <div style={{ fontSize: "0.78rem", color: "#15803d", marginTop: 2 }}>
                          Select your estimated arrival window. Walk-in tests are confirmed upon arrival at the facility.
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Morning Slots */}
                  {morningSlots.length > 0 && (
                    <div style={{ marginBottom: 20 }}>
                      <div style={{
                        fontSize: "0.82rem",
                        color: "var(--cm-navy, #0f172a)",
                        marginBottom: 10,
                        fontWeight: 700,
                        display: "flex",
                        alignItems: "center",
                        gap: 6
                      }}>
                        <span style={{ fontSize: "1.1rem" }}>🌅</span> {
                          isDoctorBooking
                            ? `${isDoctorVideo ? "Video Consultation" : "Doctor OP"} Morning Slots (${doctorSlotDuration}m intervals)`
                            : isHomeCollection
                            ? "Home Sample Collection Window (6:00 AM – 11:00 AM)"
                            : isWalkin
                            ? "Morning Walk-in Hours (7:00 AM – 11:30 AM)"
                            : "Morning Slots (8:00 AM – 11:30 AM)"
                        }
                      </div>
                      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(110px, 1fr))", gap: 10 }}>
                        {morningSlots.map((t) => {
                          const isSelected = selectedSlot === t;
                          const isBooked = isSlotBooked(t);
                          return (
                            <div
                              key={t}
                              style={{
                                padding: "10px 8px",
                                borderRadius: 10,
                                textAlign: "center",
                                cursor: isBooked ? "not-allowed" : "pointer",
                                fontSize: "0.85rem",
                                fontWeight: 700,
                                border: isBooked
                                  ? "1px dashed #cbd5e1"
                                  : isSelected
                                  ? "1.5px solid rgba(255, 255, 255, 0.4)"
                                  : "1px solid rgba(2, 132, 199, 0.22)",
                                background: isBooked
                                  ? "#f8fafc"
                                  : isSelected
                                  ? "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)"
                                  : "rgba(255, 255, 255, 0.78)",
                                backdropFilter: "blur(10px)",
                                WebkitBackdropFilter: "blur(10px)",
                                color: isBooked ? "#94a3b8" : isSelected ? "#ffffff" : "var(--cm-navy, #0f172a)",
                                opacity: isBooked ? 0.6 : 1,
                                boxShadow: isBooked
                                  ? "none"
                                  : isSelected
                                  ? "0 6px 18px -2px rgba(2, 132, 199, 0.45), inset 0 1px 1px rgba(255, 255, 255, 0.45)"
                                  : "0 2px 6px rgba(2, 132, 199, 0.05), inset 0 1px 0 rgba(255, 255, 255, 0.9)",
                                transition: "all 0.2s cubic-bezier(0.16, 1, 0.3, 1)",
                              }}
                              onClick={() => {
                                if (isBooked) return;
                                setSelectedSlot(t);
                                setError("");
                              }}
                            >
                              <div>{formatSlotLabel(t)}</div>
                              {isBooked && (
                                <div style={{ fontSize: "0.65rem", color: "#dc2626", fontWeight: 800, marginTop: 2, letterSpacing: "0.4px" }}>
                                  BOOKED
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}

                  {/* Afternoon & Evening Slots */}
                  {afternoonEveningSlots.length > 0 && (
                    <div style={{ marginBottom: 20 }}>
                      <div style={{
                        fontSize: "0.82rem",
                        color: "var(--cm-navy, #0f172a)",
                        marginBottom: 10,
                        fontWeight: 700,
                        display: "flex",
                        alignItems: "center",
                        gap: 6
                      }}>
                        <span style={{ fontSize: "1.1rem" }}>🌆</span> {
                          isDoctorBooking
                            ? `${isDoctorVideo ? "Video Consultation" : "Doctor OP"} Afternoon & Evening Slots (${doctorSlotDuration}m intervals)`
                            : isWalkin
                            ? "Afternoon & Evening Walk-in Hours (12:00 PM – 8:30 PM)"
                            : "Afternoon & Evening Slots (12:00 PM – 8:00 PM)"
                        }
                      </div>
                      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(110px, 1fr))", gap: 10 }}>
                        {afternoonEveningSlots.map((t) => {
                          const isSelected = selectedSlot === t;
                          const isBooked = isSlotBooked(t);
                          return (
                            <div
                              key={t}
                              style={{
                                padding: "10px 8px",
                                borderRadius: 10,
                                textAlign: "center",
                                cursor: isBooked ? "not-allowed" : "pointer",
                                fontSize: "0.85rem",
                                fontWeight: 700,
                                border: isBooked
                                  ? "1px dashed #cbd5e1"
                                  : isSelected
                                  ? "1.5px solid rgba(255, 255, 255, 0.4)"
                                  : "1px solid rgba(2, 132, 199, 0.22)",
                                background: isBooked
                                  ? "#f8fafc"
                                  : isSelected
                                  ? "linear-gradient(135deg, #0284c7 0%, #0369a1 100%)"
                                  : "rgba(255, 255, 255, 0.78)",
                                backdropFilter: "blur(10px)",
                                WebkitBackdropFilter: "blur(10px)",
                                color: isBooked ? "#94a3b8" : isSelected ? "#ffffff" : "var(--cm-navy, #0f172a)",
                                opacity: isBooked ? 0.6 : 1,
                                boxShadow: isBooked
                                  ? "none"
                                  : isSelected
                                  ? "0 6px 18px -2px rgba(2, 132, 199, 0.45), inset 0 1px 1px rgba(255, 255, 255, 0.45)"
                                  : "0 2px 6px rgba(2, 132, 199, 0.05), inset 0 1px 0 rgba(255, 255, 255, 0.9)",
                                transition: "all 0.2s cubic-bezier(0.16, 1, 0.3, 1)",
                              }}
                              onClick={() => {
                                if (isBooked) return;
                                setSelectedSlot(t);
                                setError("");
                              }}
                            >
                              <div>{formatSlotLabel(t)}</div>
                              {isBooked && (
                                <div style={{ fontSize: "0.65rem", color: "#dc2626", fontWeight: 800, marginTop: 2, letterSpacing: "0.4px" }}>
                                  BOOKED
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </>
              );
            })()}

            {/* Total Fee & Summary (Clean glassmorphic CallMedex layout) */}
            {selectedDate && selectedSlot && !isDayClosed(selectedDate) && (
              <div style={{
                padding: "18px 20px",
                background: "rgba(240, 253, 244, 0.85)",
                backdropFilter: "blur(12px)",
                WebkitBackdropFilter: "blur(12px)",
                borderRadius: 14,
                border: "1px solid rgba(34, 197, 94, 0.25)",
                boxShadow: "0 8px 24px -6px rgba(34, 197, 94, 0.12), inset 0 1px 0 rgba(255, 255, 255, 0.8)",
                marginBottom: 20
              }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start" }}>
                  <div>
                    <div style={{ fontWeight: 800, color: "#166534", fontSize: "0.95rem" }}>
                      📅 {selectedDate} at {formatSlotLabel(selectedSlot)}
                    </div>
                    <div style={{ fontSize: "0.82rem", color: "#15803d", marginTop: 3 }}>
                      {selectedDoctor ? selectedDoctor.name : selectedOrg?.organization_name || selectedOrg?.name || (selectedTests.length > 0 ? `${selectedTests.length} test(s) selected` : "Appointment")}
                    </div>
                    {selectedDoctor && (
                      <div style={{ marginTop: 6 }}>
                        <button
                          type="button"
                          onClick={() => setCredentialsModalDoc(selectedDoctor)}
                          style={{
                            background: "none",
                            border: "none",
                            color: "#0284c7",
                            fontSize: "0.78rem",
                            fontWeight: 700,
                            cursor: "pointer",
                            display: "inline-flex",
                            alignItems: "center",
                            gap: 4,
                            padding: 0,
                          }}
                        >
                          <ShieldCheck size={14} /> View Doctor Profile &amp; Tariff Justification
                        </button>
                      </div>
                    )}
                  </div>
                  <div style={{ fontSize: "1.4rem", fontWeight: 900, color: "#15803d" }}>₹{fee}</div>
                </div>
              </div>
            )}

            <PaymentModeSelector
              serviceKey={bookingType === "doctor" || bookingType === "video_consult" || bookingType === "home_doctor" ? "consultation" : "lab_test"}
              amount={fee}
              value={paymentMethod}
              onChange={setPaymentMethod}
              config={payConfig}
            />

            <div style={{ display: "flex", gap: 12 }}>
              {/* Lab's step 2 is "Choose Tests" (no centre step); every other
                  flow that reaches this date step still has a step 3. */}
              <button className="btn btn-secondary" onClick={() => setStep(bookingType === "lab" || bookingType === "video_consult" || bookingType === "home_doctor" ? 2 : 3)}>← Back</button>
              <button
                className="btn btn-primary"
                style={{
                  flex: 1,
                  borderRadius: 10,
                  backgroundColor: (!selectedDate || !selectedSlot || isDayClosed(selectedDate) || (bookingType === "home_doctor" && !dispatchAddress.trim()) || loading) ? "#94a3b8" : "#0284c7",
                  opacity: (!selectedDate || !selectedSlot || isDayClosed(selectedDate) || (bookingType === "home_doctor" && !dispatchAddress.trim()) || loading) ? 0.65 : 1,
                  cursor: (!selectedDate || !selectedSlot || isDayClosed(selectedDate) || (bookingType === "home_doctor" && !dispatchAddress.trim()) || loading) ? "not-allowed" : "pointer",
                }}
                disabled={!selectedDate || !selectedSlot || isDayClosed(selectedDate) || (bookingType === "home_doctor" && !dispatchAddress.trim()) || loading}
                onClick={handleConfirm}
              >
                {loading
                  ? "Confirming..."
                  : !payConfig.payments_enabled || paymentMethod === "test_bypass"
                  ? "Confirm Test Booking"
                  : payConfig.show_price_breakdown
                  ? `Confirm Booking · ₹${fee}`
                  : "Confirm Booking"}
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 5: On-Demand Dispatch Confirmation ─── */}
        {step === 5 && isOnDemand && (
          <div className="card" style={{ padding: 32 }}>
            <h3 style={{ fontSize: "1.05rem", marginBottom: 6, color: "#1a2b4a" }}>
              {bookingType === "home_collection" || isUrgentHomeLab ? "🩸 Confirm Home Sample Collection" : "🏠 Confirm Home Visit"}
            </h3>
            <p style={{ fontSize: "0.85rem", color: "#64748b", marginBottom: 20 }}>A verified healthcare provider will be dispatched to your location.</p>

            <div style={{ padding: 16, backgroundColor: "#f8fafc", borderRadius: 10, border: "1px solid #cbd5e1", marginBottom: 14 }}>
              <div style={{ fontWeight: 700, color: "#0f172a", marginBottom: 6 }}>📍 Location: {dispatchAddress}</div>
              {payConfig.show_price_breakdown && (
                <div style={{ fontWeight: 800, color: "#059669", fontSize: "1.1rem" }}>Total: ₹{fee}</div>
              )}
            </div>

            <PaymentModeSelector
              serviceKey="lab_test"
              amount={fee}
              value={paymentMethod}
              onChange={setPaymentMethod}
              config={payConfig}
            />

            <div style={{ display: "flex", gap: 12 }}>
              <button className="btn btn-secondary" onClick={() => setStep(2)}>← Back</button>
              <button
                className="btn btn-primary"
                style={{ flex: 1, borderRadius: 10, backgroundColor: "#059669" }}
                disabled={loading}
                onClick={handleDispatchNow}
              >
                {loading ? "Dispatching..." : "⚡ Confirm & Dispatch Now"}
              </button>
            </div>
          </div>
        )}

        {/* ─── STEP 10: Confirmation Screen ─── */}
        {step === 10 && bookingResult && (
          <div className="card" style={{ padding: 40, textAlign: "center" }}>
            <div style={{ fontSize: "3rem", marginBottom: 12 }}>🎉</div>
            <h3 style={{ fontSize: "1.4rem", color: "#0f172a", fontWeight: 800, marginBottom: 8 }}>
              {bookingResult.payment_status === "qr_submitted_unverified"
                ? "Payment Submitted — Bank Verification Pending"
                : "Booking Confirmed Successfully!"}
            </h3>
            <p style={{ fontSize: "0.9rem", color: "#64748b", marginBottom: 24 }}>
              {bookingResult.payment_status === "qr_submitted_unverified"
                ? bookingResult.allow_immediate_access === false
                  ? "Your UTR has been recorded. Your booking will activate once our accounts team verifies the transfer against the bank statement."
                  : "Your UTR has been recorded and is awaiting bank statement verification by our accounts team. You can proceed with your appointment now."
                : "Your appointment has been registered on CallMedex."}
            </p>

            <div style={{ backgroundColor: "#f8fafc", padding: 20, borderRadius: 12, border: "1px solid #e2e8f0", textAlign: "left", marginBottom: 24 }}>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 8 }}>
                <span style={{ color: "#64748b" }}>Booking Reference</span>
                <span style={{ fontWeight: 700, color: "#0f172a" }}>#{bookingResult.id?.substring(0, 8) || "CMD-8921"}</span>
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 8 }}>
                <span style={{ color: "#64748b" }}>Date & Time</span>
                <span style={{ fontWeight: 700, color: "#0f172a" }}>{selectedDate || "Today"} at {formatSlotLabel(selectedSlot || "09:00")}</span>
              </div>
              {bookingResult.utr_number && (
                <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 8 }}>
                  <span style={{ color: "#64748b" }}>Submitted UTR</span>
                  <span style={{ fontWeight: 700, color: "#0f4c5c" }}>{bookingResult.utr_number}</span>
                </div>
              )}
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <span style={{ color: "#64748b" }}>
                  {bookingResult.payment_status === "qr_submitted_unverified" ? "Amount (Pending Bank Verification)" : "Amount Paid"}
                </span>
                <span style={{ fontWeight: 800, color: bookingResult.payment_status === "qr_submitted_unverified" ? "#b45309" : "#059669" }}>₹{fee}</span>
              </div>
            </div>

            {/* Walk-in lab booking: the centre is revealed here, on the
                confirmed booking, never during test selection — the patient
                books CallMedex, not a named lab. */}
            {bookingResult.allocated_centre && (
              <div style={{ backgroundColor: "#fff7ed", padding: 16, borderRadius: 12, border: "1px solid #fed7aa", textAlign: "left", marginBottom: 24 }}>
                <div style={{ fontWeight: 700, color: "#9a3412", marginBottom: 4 }}>📍 Visit this CallMedex partner centre</div>
                <div style={{ fontWeight: 700, color: "#0f172a" }}>{bookingResult.allocated_centre.name}</div>
                <div style={{ color: "#64748b", fontSize: "0.85rem" }}>{bookingResult.allocated_centre.address}</div>
              </div>
            )}

            <div style={{ display: "flex", gap: 12, justifyContent: "center", flexWrap: "wrap" }}>
              {bookingType === "video_consult" && bookingResult?.id && (
                <a
                  href={`/consultation/${encodeURIComponent(selectedDoctor?.doctor_user_id || selectedDoctor?.id || bookingResult.provider_id || "doc")}?booking_id=${encodeURIComponent(bookingResult.id)}&name=${encodeURIComponent(selectedDoctor?.name || "Doctor")}&spec=${encodeURIComponent(selectedDoctor?.specialization || "")}&fee=${fee}`}
                  className="btn btn-primary"
                  style={{ borderRadius: 10, backgroundColor: "#059669" }}
                >
                  Open Video Consultation Room →
                </a>
              )}
              <a href="/dashboard/patient" className="btn btn-primary" style={{ borderRadius: 10, backgroundColor: "#0284c7" }}>
                Go to My Dashboard
              </a>
              <button
                className="btn btn-secondary"
                style={{ borderRadius: 10 }}
                onClick={() => {
                  setStep(1);
                  setBookingType("");
                  setSelectedOrg(null);
                  setSelectedDoctor(null);
                  setSelectedTest(null);
                  setSelectedTests([]);
                  setSelectedDate("");
                  setSelectedSlot("");
                  setError("");
                  setLabState("");
                  setLabDistrict("");
                  setLabLocationDetected(false);
                  setDeepLinkedTest(null);
                  setDeepLinkedChecked(false);
                }}
              >
                Book Another
              </button>
            </div>
          </div>
        )}

        {/* ─── Glassmorphic Doctor Clinical Credentials & Fee Justification Modal ─── */}
        {credentialsModalDoc && (
          <div
            style={{
              position: "fixed",
              inset: 0,
              background: "rgba(15, 23, 42, 0.75)",
              backdropFilter: "blur(12px)",
              zIndex: 9999,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              padding: 20,
            }}
            onClick={() => setCredentialsModalDoc(null)}
          >
            <div
              style={{
                maxWidth: 580,
                width: "100%",
                background: "#ffffff",
                borderRadius: 16,
                border: "1px solid rgba(2, 132, 199, 0.3)",
                boxShadow: "0 25px 50px -12px rgba(0, 0, 0, 0.25)",
                overflow: "hidden",
              }}
              onClick={(e) => e.stopPropagation()}
            >
              {/* Modal Header */}
              <div
                style={{
                  padding: "20px 24px",
                  background: "linear-gradient(135deg, #0f172a 0%, #1e293b 100%)",
                  color: "#fff",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                }}
              >
                <div>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontSize: "1.1rem", fontWeight: 800 }}>
                      {credentialsModalDoc.name?.startsWith("Dr.") ? credentialsModalDoc.name : `Dr. ${credentialsModalDoc.name || "Specialist"}`}
                    </span>
                    <span style={{ fontSize: "10px", padding: "2px 8px", borderRadius: 999, background: "#dcfce7", color: "#15803d", fontWeight: 800 }}>
                      NMC VERIFIED
                    </span>
                  </div>
                  <div style={{ fontSize: "0.8rem", color: "#94a3b8", marginTop: 2 }}>
                    {credentialsModalDoc.specialization || "General Medicine"} · {credentialsModalDoc.qualification || "MBBS, MD"}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setCredentialsModalDoc(null)}
                  style={{
                    background: "rgba(255, 255, 255, 0.1)",
                    border: "none",
                    color: "#fff",
                    width: 32,
                    height: 32,
                    borderRadius: "50%",
                    cursor: "pointer",
                    fontSize: "1.1rem",
                    display: "grid",
                    placeItems: "center",
                  }}
                >
                  ✕
                </button>
              </div>

              {/* Modal Body */}
              <div style={{ padding: "24px", maxHeight: "75vh", overflowY: "auto" }}>
                {/* Credentials Badges */}
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 20 }}>
                  <div style={{ padding: "12px 14px", borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0" }}>
                    <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 700, textTransform: "uppercase" }}>Clinical Experience</div>
                    <div style={{ fontSize: "1rem", fontWeight: 800, color: "#0f172a", marginTop: 2 }}>
                      {credentialsModalDoc.years_of_experience ? `${credentialsModalDoc.years_of_experience} Years` : "Senior Specialist"}
                    </div>
                  </div>
                  <div style={{ padding: "12px 14px", borderRadius: 10, background: "#f8fafc", border: "1px solid #e2e8f0" }}>
                    <div style={{ fontSize: "0.72rem", color: "#64748b", fontWeight: 700, textTransform: "uppercase" }}>License Verification</div>
                    <div style={{ fontSize: "0.9rem", fontWeight: 800, color: "#059669", marginTop: 2, display: "flex", alignItems: "center", gap: 4 }}>
                      <ShieldCheck size={14} /> Registered Practitioner
                    </div>
                  </div>
                </div>

                {/* Professional Presentation Bio */}
                <div style={{ marginBottom: 20 }}>
                  <h4 style={{ margin: "0 0 6px", fontSize: "0.92rem", fontWeight: 800, color: "#0f172a" }}>
                    About the Practitioner
                  </h4>
                  <p style={{ margin: 0, fontSize: "0.85rem", color: "#475569", lineHeight: 1.6 }}>
                    {credentialsModalDoc.bio || "Dedicated healthcare practitioner registered with CallMedex clinical network, offering evidence-based diagnostic reviews, comprehensive treatment protocols, and secure digital prescriptions."}
                  </p>
                </div>

                {/* Transparent Fee Justification Rationale */}
                <div
                  style={{
                    padding: "16px 18px",
                    borderRadius: 12,
                    background: "linear-gradient(135deg, rgba(2, 132, 199, 0.06) 0%, rgba(2, 132, 199, 0.12) 100%)",
                    border: "1px solid rgba(2, 132, 199, 0.25)",
                    marginBottom: 20,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                    <ShieldCheck size={16} style={{ color: "#0284c7" }} />
                    <h4 style={{ margin: 0, fontSize: "0.9rem", fontWeight: 800, color: "#0369a1" }}>
                      Transparent Consultation Fee Rationale
                    </h4>
                  </div>
                  <p style={{ margin: 0, fontSize: "0.82rem", color: "#334155", lineHeight: 1.5 }}>
                    {credentialsModalDoc.fee_justification || "Consultation fee covers complete patient history evaluation, vital assessment, personalized SOAP clinical charting, and digital e-prescription delivery with zero hidden platform markups."}
                  </p>
                  <div style={{ fontSize: "0.76rem", color: "#0284c7", fontWeight: 700, marginTop: 8 }}>
                    ✓ Direct Doctor Settlement: 80% retains to practitioner with immediate bank clearing.
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => {
                    setSelectedDoctor(credentialsModalDoc);
                    setCredentialsModalDoc(null);
                    setError("");
                  }}
                  className="btn btn-primary"
                  style={{ width: "100%", borderRadius: 10, fontWeight: 700, padding: "12px 16px" }}
                >
                  Select Dr. {credentialsModalDoc.name?.replace(/^Dr\.\s*/i, "")} &amp; Proceed →
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

export default function BookingPage() {
  return (
    <Suspense fallback={<div className="section" style={{ textAlign: "center", padding: 60 }}>Loading...</div>}>
      <BookingPageContent />
    </Suspense>
  );
}
