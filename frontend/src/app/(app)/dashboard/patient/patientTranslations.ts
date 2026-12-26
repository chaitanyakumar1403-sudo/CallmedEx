export type PatientLang = 'en' | 'te' | 'hi';

export type TrackingRoleKey =
  | 'phlebotomist'
  | 'nurse'
  | 'physiotherapist'
  | 'doctor'
  | 'dietitian'
  | 'ambulance'
  | 'pharmacy_delivery'
  | 'default';

export interface TrackingRoleCopy {
  title: string;
  roleName: string;
  broadcastingLabel: string;
  yourProvider: string;
  searchingSubtitle: string;
  enRouteSubtitle: string;
  arrivedSubtitle: string;
  enRouteBadge: string;
  callLabel: string;
  trackBtnLabel: string;
  searchStep: string;
  finalStep: string;
  otpHeading: string;
  otpTitle: string;
  otpDesc: string;
  otpAssured: string;
  visitsUnit: string;
  assignedPill: string;
  notOnWayYet: string;
}

export interface PatientTranslations {
  welcome: string;
  greeting: string;
  bookTest: string;
  familyCaregiverSwitcher: string;
  members: string;
  noFamilyMembers: string;
  addFamilyHint: string;
  self: string;
  emergencySOSTriage: string;
  twentyFourSevenActive: string;
  sosAlertDesc: (count: number) => string;
  triggerEmergencySOS: string;
  dispatched: string;
  cancel: string;
  emergencySOSBtn: string;
  emergencyConfirm: string;
  preventiveBiomarkerMatrix: string;
  biomarkerSubtitle: string;
  riskCompass: string;
  timeSeriesTrend: string;
  noBiomarkersTitle: string;
  noBiomarkersBody: string;
  readingsOnFile: string;
  biomarkersCount: (count: number) => string;
  smartMedicineCabinet: string;
  medicineCabinetSubtitle: string;
  addMedication: string;
  noMedicationsTitle: string;
  noMedicationsBody: string;
  daysSupplyRemaining: string;
  pillsRemaining: string;
  refillNeeded: string;
  dailyDosage: string;
  reorderMeds: string;
  sampleStatusTitle: string;
  sampleSteps: {
    pending: string;
    collected: string;
    inTransit: string;
    verified: string;
    sentToLab: string;
    step1_collected: string;
    step2_whatsapp: string;
  };
  actionChips: {
    aiVoice: string;
    drugShield: string;
    phleboDemo: string;
    phleboHide: string;
    doctorBriefing: string;
  };
  rapido: {
    title: string;
    sampleData: string;
    searchingSubtitle: string;
    enRouteSubtitle: string;
    arrivedSubtitle: string;
    broadcastingBadge: string;
    enRouteBadge: string;
    arrivedBadge: string;
    callPhlebo: string;
    whatsapp: string;
    atDoorstep: string;
    minsAway: (mins: number) => string;
    kmAway: (km: number) => string;
    otpTitle: string;
    otpDesc: string;
    sterileSeal: string;
    steps: {
      confirmed: string;
      search: string;
      enRoute: string;
      arrived: string;
      inLab: string;
    };
    vaccinated: string;
    sterileKits: string;
    tempBox: string;
  };
  trackingRoles: Record<TrackingRoleKey, TrackingRoleCopy>;
  kpi: {
    upcoming: string;
    upcomingSub: string;
    completed: string;
    completedSub: string;
    prescriptions: string;
    prescriptionsSub: string;
    records: string;
    recordsSub: string;
  };
  allottedSlots: {
    title: string;
    pendingCount: (count: number) => string;
    timeAllotted: string;
    accept: string;
    decline: string;
  };
  quickActions: {
    title: string;
    subtitle: string;
    urgentHomeCollection: string;
    urgentHomeCollectionSub: string;
    urgentHomeCollectionTag: string;
    urgentHomeDoctor: string;
    urgentHomeDoctorSub: string;
    urgentHomeDoctorTag: string;
    urgentHomeNurse: string;
    urgentHomeNurseSub: string;
    urgentHomeNurseTag: string;
    urgentPharmacy: string;
    urgentPharmacySub: string;
    urgentPharmacyTag: string;
    homeDietitian: string;
    homeDietitianSub: string;
    homeDietitianTag: string;
    homePhysio: string;
    homePhysioSub: string;
    homePhysioTag: string;
    videoConsult: string;
    videoConsultSub: string;
    videoConsultTag: string;
    pmjay: string;
    pmjaySub: string;
    pmjayTag: string;
    aiReports: string;
    aiReportsSub: string;
    aiReportsTag: string;
    requesting: string;
  };
  bookings: {
    title: string;
    loading: string;
    noBookings: string;
    bookFirst: string;
    viewAllHistory: string;
    trackPhlebo: string;
    quickReorder: string;
    cancel: string;
  };
  abha: {
    title: string;
    linked: string;
    synced: string;
    notLinkedDesc: string;
    manageBtn: string;
  };
  reorderModal: {
    title: string;
    subtitle: string;
    estimatedPrice: string;
    cancel: string;
    confirm: string;
    processing: string;
  };
}

export const PATIENT_TRANSLATIONS: Record<PatientLang, PatientTranslations> = {
  en: {
    welcome: "Welcome",
    greeting: "Here's your health overview for today",
    bookTest: "Book a Service",
    familyCaregiverSwitcher: "Family Caregiver Switcher",
    members: "Members",
    noFamilyMembers: "No family members added yet. Add family members in the Family Members section below to switch profiles.",
    addFamilyHint: "Add family member",
    self: "Self",
    emergencySOSTriage: "Emergency SOS Triage",
    twentyFourSevenActive: "24/7 Active",
    sosAlertDesc: (count) => `Instant dispatch alert to ${count} emergency contacts & CallMedex unit with GPS.`,
    triggerEmergencySOS: "Trigger Emergency SOS",
    dispatched: "Dispatched!",
    cancel: "Cancel",
    emergencySOSBtn: "EMERGENCY SOS",
    emergencyConfirm: "EMERGENCY SOS ALERT: This will broadcast a high-priority beacon to nearby emergency doctors and ambulance services. Your current location will be shared. Continue?",
    preventiveBiomarkerMatrix: "Preventive Biomarker Matrix",
    biomarkerSubtitle: "Lab observations on file. Clinical risk interpretation requires doctor review.",
    riskCompass: "Risk Compass",
    timeSeriesTrend: "Time-Series Trend",
    noBiomarkersTitle: "No Lab Biomarkers Recorded Yet",
    noBiomarkersBody: "Book a diagnostic lab test to start building your biomarker history and trend view.",
    readingsOnFile: "Readings On File",
    biomarkersCount: (count) => `${count} biomarker(s)`,
    smartMedicineCabinet: "My Medicines",
    medicineCabinetSubtitle: "Doses, reminders and refills in one place.",
    addMedication: "Add Medication",
    noMedicationsTitle: "No medicines added yet",
    noMedicationsBody: "Add what you take to get dose reminders and a heads-up before you run out.",
    daysSupplyRemaining: "Days Supply Remaining",
    pillsRemaining: "Pills Remaining",
    refillNeeded: "Refill soon",
    dailyDosage: "Daily Dosage",
    reorderMeds: "Re-Order All Active Prescriptions",
    sampleStatusTitle: "Track Sample Progress",
    sampleSteps: {
      pending: "Pending Collection",
      collected: "Collected",
      inTransit: "In Transit / Received",
      verified: "Verified",
      sentToLab: "Sent to Lab",
      step1_collected: "Sample Collected",
      step2_whatsapp: "Report Delivered to WhatsApp",
    },
    actionChips: {
      aiVoice: "AI Voice Scribe & Triage",
      drugShield: "DrugShield AI (80% Generic Savings)",
      phleboDemo: "Phlebo Dispatch (Demo)",
      phleboHide: "Hide Demo Tracker",
      doctorBriefing: "AI Doctor Briefing (PDF / QR)",
    },
    rapido: {
      title: "CallMedEx On-Demand Phlebo Dispatch",
      sampleData: "Sample data",
      searchingSubtitle: "Connecting with verified phlebotomists in your immediate delivery radius...",
      enRouteSubtitle: "Phlebotomist is en route with temperature-controlled cold chain sample kit.",
      arrivedSubtitle: "Phlebotomist is at your doorstep. Please share the sterile OTP to begin.",
      broadcastingBadge: "Broadcasting Request",
      enRouteBadge: "Phlebo En Route",
      arrivedBadge: "Arrived at Doorstep",
      callPhlebo: "Call Phlebo",
      whatsapp: "WhatsApp",
      atDoorstep: "At Your Doorstep",
      minsAway: (mins) => `~${mins} mins`,
      kmAway: (km) => `${km} km away`,
      otpTitle: "Share this OTP with Phlebotomist",
      otpDesc: "Share this secure code only when the phlebotomist arrives at your doorstep with sterile, tamper-evident vacutainer tubes.",
      sterileSeal: "Sterile Vacuum Seal Assured",
      steps: {
        confirmed: "Confirmed",
        search: "Phlebo Search",
        enRoute: "En Route",
        arrived: "Doorstep Arrival",
        inLab: "Sample in Lab",
      },
      vaccinated: "100% Vaccinated",
      sterileKits: "Sterile Single-Use Vacutainer Kits",
      tempBox: "2°C–8°C Temperature Monitored Box",
    },
    trackingRoles: {
      phlebotomist: {
        title: "CallMedEx On-Demand Phlebo Dispatch",
        roleName: "Phlebotomist",
        broadcastingLabel: "Certified Phlebotomists",
        yourProvider: "Your phlebotomist",
        searchingSubtitle: "Connecting with verified phlebotomists in your immediate delivery radius...",
        enRouteSubtitle: "Phlebotomist is en route with temperature-controlled cold chain sample kit.",
        arrivedSubtitle: "Phlebotomist is at your doorstep. Please share the sterile OTP to begin.",
        enRouteBadge: "Phlebo En Route",
        callLabel: "Call Phlebo",
        trackBtnLabel: "Track Phlebo",
        searchStep: "Phlebo Search",
        finalStep: "Sample in Lab",
        otpHeading: "Doorstep Sample Verification",
        otpTitle: "Share this OTP with Phlebotomist",
        otpDesc: "Share this secure code only when the phlebotomist arrives at your doorstep with sterile, tamper-evident vacutainer tubes.",
        otpAssured: "Sterile Vacuum Seal Assured",
        visitsUnit: "collections",
        assignedPill: "Phlebotomist assigned",
        notOnWayYet: "No phlebotomist is on the way yet. Live tracking appears here once your collector sets off",
      },
      nurse: {
        title: "Live Home Nurse Radar",
        roleName: "Nurse",
        broadcastingLabel: "Home Nurses",
        yourProvider: "Your nurse",
        searchingSubtitle: "Connecting with council-verified home nurses in your area...",
        enRouteSubtitle: "Your verified home nurse is en route for your scheduled bedside visit.",
        arrivedSubtitle: "Your nurse has arrived at your doorstep. Share the Arrival OTP to begin care.",
        enRouteBadge: "Nurse En Route",
        callLabel: "Call Nurse",
        trackBtnLabel: "Track Nurse",
        searchStep: "Nurse Search",
        finalStep: "Care In Progress",
        otpHeading: "Doorstep Nurse Verification",
        otpTitle: "Share Arrival OTP with Nurse",
        otpDesc: "Give this 6-digit PIN to your verified nurse only when they arrive at your doorstep.",
        otpAssured: "Verified Bedside Handshake",
        visitsUnit: "visits",
        assignedPill: "Nurse assigned",
        notOnWayYet: "No nurse is on the way yet. Live tracking appears here once your nurse sets off",
      },
      physiotherapist: {
        title: "Live Physiotherapy Tracker",
        roleName: "Physiotherapist",
        broadcastingLabel: "Physiotherapists",
        yourProvider: "Your physiotherapist",
        searchingSubtitle: "Connecting with verified physiotherapists near your location...",
        enRouteSubtitle: "Your physiotherapist is en route for your home rehabilitation session.",
        arrivedSubtitle: "Your physiotherapist has arrived. Share the Arrival OTP to begin your session.",
        enRouteBadge: "Physio En Route",
        callLabel: "Call Physiotherapist",
        trackBtnLabel: "Track Physiotherapist",
        searchStep: "Physio Search",
        finalStep: "Session In Progress",
        otpHeading: "Doorstep Physio Verification",
        otpTitle: "Share Arrival OTP with Physiotherapist",
        otpDesc: "Give this 6-digit PIN to your verified physiotherapist only when they arrive at your doorstep.",
        otpAssured: "Verified Rehab Handshake",
        visitsUnit: "sessions",
        assignedPill: "Physiotherapist assigned",
        notOnWayYet: "No physiotherapist is on the way yet. Live tracking appears here once your physiotherapist sets off",
      },
      doctor: {
        title: "Doctor Home Visit Tracker",
        roleName: "Doctor",
        broadcastingLabel: "Home-Visit Doctors",
        yourProvider: "Your doctor",
        searchingSubtitle: "Connecting with verified physicians available for a home visit nearby...",
        enRouteSubtitle: "Your home-visit doctor is en route to your location.",
        arrivedSubtitle: "Your doctor has arrived at your doorstep. Share the Arrival OTP to begin consultation.",
        enRouteBadge: "Doctor En Route",
        callLabel: "Call Doctor",
        trackBtnLabel: "Track Doctor",
        searchStep: "Doctor Search",
        finalStep: "Consultation",
        otpHeading: "Doorstep Doctor Verification",
        otpTitle: "Share Arrival OTP with Doctor",
        otpDesc: "Give this 6-digit PIN to your verified doctor only when they arrive at your doorstep.",
        otpAssured: "Verified Clinical Handshake",
        visitsUnit: "visits",
        assignedPill: "Doctor assigned",
        notOnWayYet: "No doctor is on the way yet. Live tracking appears here once your doctor sets off",
      },
      dietitian: {
        title: "Home Dietitian Tracker",
        roleName: "Dietitian",
        broadcastingLabel: "Dietitians",
        yourProvider: "Your dietitian",
        searchingSubtitle: "Connecting with verified dietitians available near your location...",
        enRouteSubtitle: "Your dietitian is en route for your nutrition consultation.",
        arrivedSubtitle: "Your dietitian has arrived. Share the Arrival OTP to begin your session.",
        enRouteBadge: "Dietitian En Route",
        callLabel: "Call Dietitian",
        trackBtnLabel: "Track Dietitian",
        searchStep: "Dietitian Search",
        finalStep: "Nutrition Session",
        otpHeading: "Doorstep Visit Verification",
        otpTitle: "Share Arrival OTP with Dietitian",
        otpDesc: "Give this 6-digit PIN to your verified dietitian only when they arrive at your doorstep.",
        otpAssured: "Verified Visit Handshake",
        visitsUnit: "sessions",
        assignedPill: "Dietitian assigned",
        notOnWayYet: "No dietitian is on the way yet. Live tracking appears here once your dietitian sets off",
      },
      ambulance: {
        title: "Live Ambulance Tracker",
        roleName: "Ambulance Crew",
        broadcastingLabel: "Ambulances",
        yourProvider: "Your ambulance crew",
        searchingSubtitle: "Alerting nearby emergency ambulances with live GPS dispatch...",
        enRouteSubtitle: "An ambulance is en route to your location.",
        arrivedSubtitle: "Your ambulance has arrived at your pickup point.",
        enRouteBadge: "Ambulance En Route",
        callLabel: "Call Ambulance",
        trackBtnLabel: "Track Ambulance",
        searchStep: "Ambulance Search",
        finalStep: "Care & Transport",
        otpHeading: "Pickup Verification",
        otpTitle: "Share Arrival OTP with Crew",
        otpDesc: "Share this code with the ambulance team at pickup if requested.",
        otpAssured: "Emergency Dispatch Verified",
        visitsUnit: "trips",
        assignedPill: "Ambulance assigned",
        notOnWayYet: "No ambulance is on the way yet. Live tracking appears here once a crew accepts",
      },
      pharmacy_delivery: {
        title: "Medicine Delivery Tracker",
        roleName: "Delivery Partner",
        broadcastingLabel: "Delivery Partners",
        yourProvider: "Your delivery partner",
        searchingSubtitle: "Assigning a verified delivery partner for your medicine order...",
        enRouteSubtitle: "Your delivery partner is en route with your medicine order.",
        arrivedSubtitle: "Your delivery partner has arrived. Share the delivery OTP to receive your order.",
        enRouteBadge: "Delivery En Route",
        callLabel: "Call Delivery Partner",
        trackBtnLabel: "Track Delivery",
        searchStep: "Partner Search",
        finalStep: "Delivered",
        otpHeading: "Delivery Verification",
        otpTitle: "Share Delivery OTP",
        otpDesc: "Share this 6-digit code only after checking your sealed medicine package at the doorstep.",
        otpAssured: "Verified Sealed Handover",
        visitsUnit: "deliveries",
        assignedPill: "Delivery assigned",
        notOnWayYet: "No delivery partner is on the way yet. Live tracking appears here once your order is dispatched",
      },
      default: {
        title: "Live Care Provider Tracker",
        roleName: "Care Provider",
        broadcastingLabel: "Care Providers",
        yourProvider: "Your care provider",
        searchingSubtitle: "Connecting with verified care providers near your location...",
        enRouteSubtitle: "Your care provider is en route to your location.",
        arrivedSubtitle: "Your care provider has arrived. Share the Arrival OTP to begin.",
        enRouteBadge: "Provider En Route",
        callLabel: "Call Care Provider",
        trackBtnLabel: "Track Provider",
        searchStep: "Provider Search",
        finalStep: "Visit In Progress",
        otpHeading: "Doorstep Visit Verification",
        otpTitle: "Share Arrival OTP with Care Provider",
        otpDesc: "Give this 6-digit PIN to your verified care provider only when they arrive at your doorstep.",
        otpAssured: "Verified Arrival Handshake",
        visitsUnit: "visits",
        assignedPill: "Provider assigned",
        notOnWayYet: "No care provider is on the way yet. Live tracking appears here once your provider sets off",
      },
    },
    kpi: {
      upcoming: "Upcoming",
      upcomingSub: "Appointments booked",
      completed: "Completed",
      completedSub: "Visits and tests done",
      prescriptions: "Medicines",
      prescriptionsSub: "Being tracked",
      records: "Health Records",
      recordsSub: "Reports on file",
    },
    allottedSlots: {
      title: "Slot Allotment Notifications",
      pendingCount: (count) => `${count} pending`,
      timeAllotted: "Time Slot Allotted",
      accept: "Accept",
      decline: "Decline",
    },
    quickActions: {
      title: "Quick Actions",
      subtitle: "Instant Doorstep Healthcare & Telemedicine",
      urgentHomeCollection: "Urgent Home Collection",
      urgentHomeCollectionSub: "Certified Phlebotomist at your doorstep in 15–30 mins.",
      urgentHomeCollectionTag: "Free Home Visit · NABL Lab",
      urgentHomeDoctor: "Urgent Home Doctor",
      urgentHomeDoctorSub: "MBBS / MD Physician physical examination & prescription.",
      urgentHomeDoctorTag: "Verified Physician",
      urgentHomeNurse: "Urgent Home Nurse",
      urgentHomeNurseSub: "IV drip, wound dressing, vitals check & post-op nursing.",
      urgentHomeNurseTag: "B.Sc Nursing Certified",
      urgentPharmacy: "Urgent Medicine Delivery",
      urgentPharmacySub: "Hyperlocal pharmacy delivery with 80% generic savings.",
      urgentPharmacyTag: "Under 45 Mins",
      homeDietitian: "Home Dietitian & Nutrition",
      homeDietitianSub: "Bedside nutritional audit, diabetes MNT & tailored diet chart.",
      homeDietitianTag: "IDA Certified · ₹800 Visit",
      homePhysio: "Home Physiotherapist",
      homePhysioSub: "Bedside joint mobilization, spine rehab & stroke recovery.",
      homePhysioTag: "MIAP Certified · ₹800 Visit",
      videoConsult: "Video Consultation",
      videoConsultSub: "Connect with specialist doctor in 60 seconds with AI summary.",
      videoConsultTag: "Instant HD Connect",
      pmjay: "AB-PMJAY Cashless",
      pmjaySub: "Government Ayushman Bharat ₹5 Lakh Cashless Coverage.",
      pmjayTag: "Zero Out-of-Pocket",
      aiReports: "AI Reports & Insights",
      aiReportsSub: "Instant plain-language translation of complex lab reports.",
      aiReportsTag: "NextGen Liquid AI",
      requesting: "Requesting...",
    },
    bookings: {
      title: "Recent Bookings",
      loading: "Loading...",
      noBookings: "No recent bookings found.",
      bookFirst: "Book Your First Service",
      viewAllHistory: "View All Bookings History",
      trackPhlebo: "Track Phlebo",
      quickReorder: "Quick Re-Order",
      cancel: "Cancel",
    },
    abha: {
      title: "ABHA Health Records",
      linked: "ABHA Linked:",
      synced: "Your health records are synced with ABDM.",
      notLinkedDesc: "Link your ABHA (Ayushman Bharat Health Account) to access your complete health history from any ABDM-registered facility.",
      manageBtn: "Manage ABHA Account",
    },
    reorderModal: {
      title: "Quick Re-Order Confirmation",
      subtitle: "Re-book your past test package or prescription order with 1 click:",
      estimatedPrice: "Estimated Price:",
      cancel: "Cancel",
      confirm: "Confirm & Re-Order",
      processing: "Processing...",
    },
  },

  te: {
    welcome: "స్వాగతం",
    greeting: "ఈ రోజు మీ ఆరోగ్య స్థూలదృష్టి ఇక్కడ ఉంది",
    bookTest: "సేవను బుక్ చేయండి",
    familyCaregiverSwitcher: "కుటుంబ సంరక్షకుల మార్పిడి",
    members: "సభ్యులు",
    noFamilyMembers: "ఇంకా కుటుంబ సభ్యులు జోడించబడలేదు. ప్రొఫైల్స్ మారడానికి దిగువన కుటుంబ సభ్యుల విభాగంలో జోడించండి.",
    addFamilyHint: "కుటుంబ సభ్యుడిని జోడించండి",
    self: "స్వీయ",
    emergencySOSTriage: "అత్యవసర SOS ట్రయాజ్",
    twentyFourSevenActive: "24/7 క్రియాశీలం",
    sosAlertDesc: (count) => `GPSతో ${count} అత్యవసర పరిచయాలు & కాల్‌మెడెక్స్ యూనిట్‌కు తక్షణ హెచ్చరిక.`,
    triggerEmergencySOS: "అత్యవసర SOS ప్రారంభించండి",
    dispatched: "పంపబడింది!",
    cancel: "రద్దు చేయండి",
    emergencySOSBtn: "అత్యవసర SOS",
    emergencyConfirm: "అత్యవసర SOS హెచ్చరిక: ఇది సమీపంలోని అత్యవసర వైద్యులు మరియు అంబులెన్స్ సేవలకు అధిక-ప్రాధాన్యత హెచ్చరికను ప్రసారం చేస్తుంది. మీ ప్రస్తుత లొకేషన్ పంచుకోబడుతుంది. కొనసాగించాలా?",
    preventiveBiomarkerMatrix: "నివారణ బయోమార్కర్ మాతృక",
    biomarkerSubtitle: "ఫైల్‌లోని ల్యాబ్ ఫలితాలు. క్లినికల్ రిస్క్ వివరణకు డాక్టర్ సమీక్ష అవసరం.",
    riskCompass: "రిస్క్ కంపాస్",
    timeSeriesTrend: "సమయ-శ్రేణి ట్రెండ్",
    noBiomarkersTitle: "ఇంకా ల్యాబ్ బయోమార్కర్‌లు నమోదు కాలేదు",
    noBiomarkersBody: "మీ బయోమార్కర్ చరిత్ర మరియు ట్రెండ్ వీక్షణను ప్రారంభించడానికి డయాగ్నస్టిక్ ల్యాబ్ టెస్ట్‌ను బుక్ చేయండి.",
    readingsOnFile: "ఫైల్‌లో రీడింగ్‌లు",
    biomarkersCount: (count) => `${count} బయోమార్కర్(లు)`,
    smartMedicineCabinet: "స్మార్ట్ మెడిసిన్ క్యాబినెట్ & రీఫిల్ రాడార్",
    medicineCabinetSubtitle: "క్రియాశీల ప్రిస్క్రిప్షన్ మాత్రలు, రోజువారీ మోతాదులు మరియు రీఫిల్ తేదీలను ట్రాక్ చేయండి.",
    addMedication: "మందును జోడించండి",
    noMedicationsTitle: "క్యాబినెట్‌లో మందులు లేవు",
    noMedicationsBody: "రోజువారీ మోతాదులు మరియు రీఫిల్ రిమైండర్లను ట్రాక్ చేయడానికి మీ మొదటి ప్రిస్క్రిప్షన్‌ను జోడించండి.",
    daysSupplyRemaining: "రోజుల నిల్వ మిగిలి ఉంది",
    pillsRemaining: "మాత్రలు మిగిలి ఉన్నాయి",
    refillNeeded: "రీఫిల్ అవసరం",
    dailyDosage: "రోజువారీ మోతాదు",
    reorderMeds: "అన్ని మందులను రీ-ఆర్డర్ చేయండి",
    sampleStatusTitle: "నమూనా పురోగతి ట్రాకింగ్",
    sampleSteps: {
      pending: "సేకరణ వేచి ఉంది",
      collected: "సేకరించబడింది",
      inTransit: "రవాణాలో ఉంది / అందింది",
      verified: "ధృవీకరించబడింది",
      sentToLab: "ల్యాబ్‌కు పంపబడింది",
      step1_collected: "నమూనా సేకరించబడింది",
      step2_whatsapp: "రిపోర్ట్ వాట్సాప్‌కు పంపబడింది",
    },
    actionChips: {
      aiVoice: "AI వాయిస్ స్క్రిబ్ & ట్రయాజ్",
      drugShield: "డ్రగ్‌షీల్డ్ AI (80% జెనరిక్ పొదుపు)",
      phleboDemo: "ఫ్లెబో డిస్పాచ్ (డెమో)",
      phleboHide: "డెమో ట్రాకర్‌ను దాచండి",
      doctorBriefing: "AI డాక్టర్ బ్రీఫింగ్ (PDF / QR)",
    },
    rapido: {
      title: "కాల్‌మెడెక్స్ ఆన్-డిమాండ్ ఫ్లెబో డిస్పాచ్",
      sampleData: "నమూనా సమాచారం",
      searchingSubtitle: "మీ డెలివరీ పరిధిలోని ధృవీకరించబడిన ఫ్లెబోటోమిస్ట్‌లను కనెక్ట్ చేస్తోంది...",
      enRouteSubtitle: "ఉష్ణోగ్రత-నియంత్రిత కోల్డ్ చైన్ నమూనా కిట్‌తో ఫ్లెబోటోమిస్ట్ వస్తున్నారు.",
      arrivedSubtitle: "ఫ్లెబోటోమిస్ట్ మీ ఇంటి వద్దకు చేరుకున్నారు. ప్రారంభించడానికి స్టెరైల్ OTPని పంచుకోండి.",
      broadcastingBadge: "అభ్యర్థన ప్రసారం అవుతోంది",
      enRouteBadge: "ఫ్లెబో వస్తున్నారు",
      arrivedBadge: "ఇంటి వద్దకు వచ్చారు",
      callPhlebo: "ఫ్లెబోకు కాల్ చేయండి",
      whatsapp: "వాట్సాప్",
      atDoorstep: "మీ ఇంటి వద్ద ఉన్నారు",
      minsAway: (mins) => `~${mins} నిమిషాల్లో`,
      kmAway: (km) => `${km} కి.మీ దూరంలో`,
      otpTitle: "ఈ OTPని ఫ్లెబోటోమిస్ట్‌తో పంచుకోండి",
      otpDesc: "స్టెరైల్, ట్యాంపర్-ఎవిడెంట్ వాక్యుటైనర్ ట్యూబ్‌లతో ఫ్లెబోటోమిస్ట్ వచ్చినప్పుడు మాత్రమే ఈ కోడ్‌ను పంచుకోండి.",
      sterileSeal: "స్టెరైల్ వాక్యూమ్ సీల్ హామీ",
      steps: {
        confirmed: "నిర్ధారించబడింది",
        search: "ఫ్లెబో అన్వేషణ",
        enRoute: "వస్తున్నారు",
        arrived: "చేరుకున్నారు",
        inLab: "ల్యాబ్‌లో నమూనా",
      },
      vaccinated: "100% వ్యాక్సిన్ చేయబడింది",
      sterileKits: "స్టెరైల్ సింగిల్-యూజ్ కిట్‌లు",
      tempBox: "2°C–8°C ఉష్ణోగ్రత నియంత్రిత బాక్స్",
    },
    trackingRoles: {
      phlebotomist: {
        title: "కాల్‌మెడెక్స్ ఆన్-డిమాండ్ ఫ్లెబో డిస్పాచ్",
        roleName: "ఫ్లెబోటోమిస్ట్",
        broadcastingLabel: "ధృవీకరించబడిన ఫ్లెబోటోమిస్ట్‌లు",
        yourProvider: "మీ ఫ్లెబోటోమిస్ట్",
        searchingSubtitle: "మీ డెలివరీ పరిధిలోని ధృవీకరించబడిన ఫ్లెబోటోమిస్ట్‌లను కనెక్ట్ చేస్తోంది...",
        enRouteSubtitle: "ఉష్ణోగ్రత-నియంత్రిత కోల్డ్ చైన్ నమూనా కిట్‌తో ఫ్లెబోటోమిస్ట్ వస్తున్నారు.",
        arrivedSubtitle: "ఫ్లెబోటోమిస్ట్ మీ ఇంటి వద్దకు చేరుకున్నారు. ప్రారంభించడానికి స్టెరైల్ OTPని పంచుకోండి.",
        enRouteBadge: "ఫ్లెబో వస్తున్నారు",
        callLabel: "ఫ్లెబోకు కాల్ చేయండి",
        trackBtnLabel: "ఫ్లెబోను ట్రాక్ చేయండి",
        searchStep: "ఫ్లెబో అన్వేషణ",
        finalStep: "ల్యాబ్‌లో నమూనా",
        otpHeading: "ఇంటి వద్ద నమూనా ధృవీకరణ",
        otpTitle: "ఈ OTPని ఫ్లెబోటోమిస్ట్‌తో పంచుకోండి",
        otpDesc: "స్టెరైల్, ట్యాంపర్-ఎవిడెంట్ వాక్యుటైనర్ ట్యూబ్‌లతో ఫ్లెబోటోమిస్ట్ వచ్చినప్పుడు మాత్రమే ఈ కోడ్‌ను పంచుకోండి.",
        otpAssured: "స్టెరైల్ వాక్యూమ్ సీల్ హామీ",
        visitsUnit: "సేకరణలు",
        assignedPill: "ఫ్లెబోటోమిస్ట్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా ఫ్లెబోటోమిస్ట్ బయలుదేరలేదు. మీ కలెక్టర్ బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      nurse: {
        title: "లైవ్ హోమ్ నర్స్ రాడార్",
        roleName: "నర్స్",
        broadcastingLabel: "హోమ్ నర్సులు",
        yourProvider: "మీ నర్స్",
        searchingSubtitle: "మీ ప్రాంతంలోని ధృవీకరించబడిన హోమ్ నర్సులతో కనెక్ట్ అవుతోంది...",
        enRouteSubtitle: "మీ ధృవీకరించబడిన హోమ్ నర్స్ మీ ఇంటి వద్ద సంరక్షణ కోసం వస్తున్నారు.",
        arrivedSubtitle: "మీ నర్స్ మీ ఇంటి వద్దకు చేరుకున్నారు. సంరక్షణ ప్రారంభించడానికి Arrival OTP పంచుకోండి.",
        enRouteBadge: "నర్స్ వస్తున్నారు",
        callLabel: "నర్స్‌కు కాల్ చేయండి",
        trackBtnLabel: "నర్స్‌ను ట్రాక్ చేయండి",
        searchStep: "నర్స్ అన్వేషణ",
        finalStep: "సంరక్షణ కొనసాగుతోంది",
        otpHeading: "ఇంటి వద్ద నర్స్ ధృవీకరణ",
        otpTitle: "నర్స్‌తో Arrival OTP పంచుకోండి",
        otpDesc: "ధృవీకరించబడిన నర్స్ మీ ఇంటి వద్దకు వచ్చినప్పుడు మాత్రమే ఈ 6-అంకెల PIN ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన రాక హామీ",
        visitsUnit: "సందర్శనలు",
        assignedPill: "నర్స్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా నర్స్ బయలుదేరలేదు. మీ నర్స్ బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      physiotherapist: {
        title: "లైవ్ ఫిజియోథెరపీ ట్రాకర్",
        roleName: "ఫిజియోథెరపిస్ట్",
        broadcastingLabel: "ఫిజియోథెరపిస్టులు",
        yourProvider: "మీ ఫిజియోథెరపిస్ట్",
        searchingSubtitle: "మీ ప్రాంతంలోని ధృవీకరించబడిన ఫిజియోథెరపిస్టులతో కనెక్ట్ అవుతోంది...",
        enRouteSubtitle: "మీ ఫిజియోథెరపిస్ట్ హోమ్ రీహాబ్ సెషన్ కోసం వస్తున్నారు.",
        arrivedSubtitle: "మీ ఫిజియోథెరపిస్ట్ చేరుకున్నారు. సెషన్ ప్రారంభించడానికి Arrival OTP పంచుకోండి.",
        enRouteBadge: "ఫిజియో వస్తున్నారు",
        callLabel: "ఫిజియోథెరపిస్ట్‌కు కాల్ చేయండి",
        trackBtnLabel: "ఫిజియోథెరపిస్ట్‌ను ట్రాక్ చేయండి",
        searchStep: "ఫిజియో అన్వేషణ",
        finalStep: "సెషన్ కొనసాగుతోంది",
        otpHeading: "ఇంటి వద్ద ఫిజియో ధృవీకరణ",
        otpTitle: "ఫిజియోథెరపిస్ట్‌తో Arrival OTP పంచుకోండి",
        otpDesc: "ధృవీకరించబడిన ఫిజియోథెరపిస్ట్ మీ ఇంటి వద్దకు వచ్చినప్పుడు మాత్రమే ఈ 6-అంకెల PIN ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన రాక హామీ",
        visitsUnit: "సెషన్లు",
        assignedPill: "ఫిజియోథెరపిస్ట్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా ఫిజియోథెరపిస్ట్ బయలుదేరలేదు. బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      doctor: {
        title: "డాక్టర్ హోమ్ విజిట్ ట్రాకర్",
        roleName: "డాక్టర్",
        broadcastingLabel: "హోమ్-విజిట్ డాక్టర్లు",
        yourProvider: "మీ డాక్టర్",
        searchingSubtitle: "మీ సమీపంలోని హోమ్-విజిట్ వైద్యులతో కనెక్ట్ అవుతోంది...",
        enRouteSubtitle: "మీ హోమ్-విజిట్ డాక్టర్ మీ ఇంటికి వస్తున్నారు.",
        arrivedSubtitle: "మీ డాక్టర్ చేరుకున్నారు. కన్సల్టేషన్ ప్రారంభించడానికి Arrival OTP పంచుకోండి.",
        enRouteBadge: "డాక్టర్ వస్తున్నారు",
        callLabel: "డాక్టర్‌కు కాల్ చేయండి",
        trackBtnLabel: "డాక్టర్‌ను ట్రాక్ చేయండి",
        searchStep: "డాక్టర్ అన్వేషణ",
        finalStep: "కన్సల్టేషన్",
        otpHeading: "ఇంటి వద్ద డాక్టర్ ధృవీకరణ",
        otpTitle: "డాక్టర్‌తో Arrival OTP పంచుకోండి",
        otpDesc: "ధృవీకరించబడిన డాక్టర్ మీ ఇంటి వద్దకు వచ్చినప్పుడు మాత్రమే ఈ 6-అంకెల PIN ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన క్లినికల్ రాక",
        visitsUnit: "సందర్శనలు",
        assignedPill: "డాక్టర్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా డాక్టర్ బయలుదేరలేదు. మీ డాక్టర్ బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      dietitian: {
        title: "హోమ్ డైటీషియన్ ట్రాకర్",
        roleName: "డైటీషియన్",
        broadcastingLabel: "డైటీషియన్లు",
        yourProvider: "మీ డైటీషియన్",
        searchingSubtitle: "మీ సమీపంలోని ధృవీకరించబడిన డైటీషియన్లతో కనెక్ట్ అవుతోంది...",
        enRouteSubtitle: "మీ డైటీషియన్ పోషకాహార కన్సల్టేషన్ కోసం వస్తున్నారు.",
        arrivedSubtitle: "మీ డైటీషియన్ చేరుకున్నారు. సెషన్ ప్రారంభించడానికి Arrival OTP పంచుకోండి.",
        enRouteBadge: "డైటీషియన్ వస్తున్నారు",
        callLabel: "డైటీషియన్‌కు కాల్ చేయండి",
        trackBtnLabel: "డైటీషియన్‌ను ట్రాక్ చేయండి",
        searchStep: "డైటీషియన్ అన్వేషణ",
        finalStep: "సెషన్ కొనసాగుతోంది",
        otpHeading: "ఇంటి వద్ద సందర్శన ధృవీకరణ",
        otpTitle: "డైటీషియన్‌తో Arrival OTP పంచుకోండి",
        otpDesc: "ధృవీకరించబడిన డైటీషియన్ మీ ఇంటి వద్దకు వచ్చినప్పుడు మాత్రమే ఈ 6-అంకెల PIN ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన రాక హామీ",
        visitsUnit: "సెషన్లు",
        assignedPill: "డైటీషియన్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా డైటీషియన్ బయలుదేరలేదు. బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      ambulance: {
        title: "లైవ్ అంబులెన్స్ ట్రాకర్",
        roleName: "అంబులెన్స్ బృందం",
        broadcastingLabel: "అంబులెన్స్‌లు",
        yourProvider: "మీ అంబులెన్స్ బృందం",
        searchingSubtitle: "సమీపంలోని అత్యవసర అంబులెన్స్‌లకు GPS హెచ్చరిక పంపుతోంది...",
        enRouteSubtitle: "అంబులెన్స్ మీ లొకేషన్‌కు వస్తోంది.",
        arrivedSubtitle: "అంబులెన్స్ మీ పికప్ పాయింట్‌కు చేరుకుంది.",
        enRouteBadge: "అంబులెన్స్ వస్తోంది",
        callLabel: "అంబులెన్స్‌కు కాల్ చేయండి",
        trackBtnLabel: "అంబులెన్స్‌ను ట్రాక్ చేయండి",
        searchStep: "అంబులెన్స్ అన్వేషణ",
        finalStep: "రవాణా",
        otpHeading: "పికప్ ధృవీకరణ",
        otpTitle: "బృందంతో Arrival OTP పంచుకోండి",
        otpDesc: "అవసరమైతే పికప్ వద్ద అంబులెన్స్ బృందానికి ఈ కోడ్ ఇవ్వండి.",
        otpAssured: "అత్యవసర డిస్పాచ్ ధృవీకరించబడింది",
        visitsUnit: "ట్రిప్పులు",
        assignedPill: "అంబులెన్స్ కేటాయించబడింది",
        notOnWayYet: "ఇంకా అంబులెన్స్ బయలుదేరలేదు. బృందం అంగీకరించిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      pharmacy_delivery: {
        title: "మందుల డెలివరీ ట్రాకర్",
        roleName: "డెలివరీ భాగస్వామి",
        broadcastingLabel: "డెలివరీ భాగస్వాములు",
        yourProvider: "మీ డెలివరీ భాగస్వామి",
        searchingSubtitle: "మీ మందుల ఆర్డర్ కోసం ధృవీకరించబడిన డెలివరీ భాగస్వామిని కేటాయిస్తోంది...",
        enRouteSubtitle: "మీ మందుల ఆర్డర్‌తో డెలివరీ భాగస్వామి వస్తున్నారు.",
        arrivedSubtitle: "డెలివరీ భాగస్వామి చేరుకున్నారు. ఆర్డర్ పొందడానికి OTP పంచుకోండి.",
        enRouteBadge: "డెలివరీ వస్తోంది",
        callLabel: "డెలివరీ భాగస్వామికి కాల్ చేయండి",
        trackBtnLabel: "డెలివరీని ట్రాక్ చేయండి",
        searchStep: "భాగస్వామి అన్వేషణ",
        finalStep: "డెలివరీ అయింది",
        otpHeading: "డెలివరీ ధృవీకరణ",
        otpTitle: "డెలివరీ OTP పంచుకోండి",
        otpDesc: "మీ సీల్ చేసిన మందుల ప్యాకేజీని తనిఖీ చేసిన తర్వాతే ఈ 6-అంకెల కోడ్ ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన సీల్ హ్యాండోవర్",
        visitsUnit: "డెలివరీలు",
        assignedPill: "డెలివరీ కేటాయించబడింది",
        notOnWayYet: "ఇంకా డెలివరీ బయలుదేరలేదు. ఆర్డర్ పంపబడిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
      default: {
        title: "లైవ్ కేర్ ప్రొవైడర్ ట్రాకర్",
        roleName: "కేర్ ప్రొవైడర్",
        broadcastingLabel: "కేర్ ప్రొవైడర్లు",
        yourProvider: "మీ కేర్ ప్రొవైడర్",
        searchingSubtitle: "మీ సమీపంలోని ధృవీకరించబడిన కేర్ ప్రొవైడర్లతో కనెక్ట్ అవుతోంది...",
        enRouteSubtitle: "మీ కేర్ ప్రొవైడర్ మీ లొకేషన్‌కు వస్తున్నారు.",
        arrivedSubtitle: "మీ కేర్ ప్రొవైడర్ చేరుకున్నారు. ప్రారంభించడానికి Arrival OTP పంచుకోండి.",
        enRouteBadge: "ప్రొవైడర్ వస్తున్నారు",
        callLabel: "కేర్ ప్రొవైడర్‌కు కాల్ చేయండి",
        trackBtnLabel: "ప్రొవైడర్‌ను ట్రాక్ చేయండి",
        searchStep: "ప్రొవైడర్ అన్వేషణ",
        finalStep: "సందర్శన కొనసాగుతోంది",
        otpHeading: "ఇంటి వద్ద సందర్శన ధృవీకరణ",
        otpTitle: "కేర్ ప్రొవైడర్‌తో Arrival OTP పంచుకోండి",
        otpDesc: "ధృవీకరించబడిన కేర్ ప్రొవైడర్ మీ ఇంటి వద్దకు వచ్చినప్పుడు మాత్రమే ఈ 6-అంకెల PIN ఇవ్వండి.",
        otpAssured: "ధృవీకరించబడిన రాక హామీ",
        visitsUnit: "సందర్శనలు",
        assignedPill: "ప్రొవైడర్ కేటాయించబడ్డారు",
        notOnWayYet: "ఇంకా కేర్ ప్రొవైడర్ బయలుదేరలేదు. బయలుదేరిన తర్వాత లైవ్ ట్రాకింగ్ ఇక్కడ కనిపిస్తుంది",
      },
    },
    kpi: {
      upcoming: "రాబోయే నియామకాలు",
      upcomingSub: "షెడ్యూల్ చేసిన బుకింగ్‌లు",
      completed: "పూర్తయిన సేవలు",
      completedSub: "అందించిన గత సంరక్షణ",
      prescriptions: "క్రియాశీల ప్రిస్క్రిప్షన్లు",
      prescriptionsSub: "రెగ్యులర్ మందులు",
      records: "ఆరోగ్య రికార్డులు",
      recordsSub: "డయాగ్నస్టిక్ ల్యాబ్ నివేదికలు",
    },
    allottedSlots: {
      title: "స్లాట్ కేటాయింపు నోటిఫికేషన్లు",
      pendingCount: (count) => `${count} పెండింగ్‌లో ఉన్నాయి`,
      timeAllotted: "సమయ స్లాట్ కేటాయించబడింది",
      accept: "అంగీకరించు",
      decline: "తిరస్కరించు",
    },
    quickActions: {
      title: "త్వరిత చర్యలు",
      subtitle: "తక్షణ ఇంటి వద్ద ఆరోగ్య సంరక్షణ & టెలిమెడిసిన్",
      urgentHomeCollection: "అత్యవసర హోమ్ నమూనా సేకరణ",
      urgentHomeCollectionSub: "15–30 నిమిషాల్లో మీ ఇంటి వద్ద సర్టిఫైడ్ ఫ్లెబోటోమిస్ట్.",
      urgentHomeCollectionTag: "ఉచిత హోమ్ విజిట్ · NABL ల్యాబ్",
      urgentHomeDoctor: "అత్యవసర హోమ్ డాక్టర్",
      urgentHomeDoctorSub: "MBBS / MD ఫిజిషియన్ శారీరక పరీక్ష & ప్రిస్క్రిప్షన్.",
      urgentHomeDoctorTag: "ధృవీకరించబడిన వైద్యుడు",
      urgentHomeNurse: "అత్యవసర హోమ్ నర్స్",
      urgentHomeNurseSub: "IV డ్రిప్, గాయం డ్రెస్సింగ్, వైటల్స్ చెక్ & సర్జరీ తర్వాతి సంరక్షణ.",
      urgentHomeNurseTag: "B.Sc నర్సింగ్ సర్టిఫైడ్",
      urgentPharmacy: "అత్యవసర మందుల డెలివరీ",
      urgentPharmacySub: "80% జెనరిక్ పొదుపుతో సమీప ఫార్మసీ డెలివరీ.",
      urgentPharmacyTag: "45 నిమిషాల లోపు",
      homeDietitian: "హోమ్ డైటీషియన్ & న్యూట్రిషన్",
      homeDietitianSub: "ఇంటి వద్దే పోషకాహార ఆడిట్, మధుమేహం MNT & డైట్ చార్ట్.",
      homeDietitianTag: "IDA సర్టిఫైడ్ · ₹800 విజిట్",
      homePhysio: "హోమ్ ఫిజియోథెరపిస్ట్",
      homePhysioSub: "కీళ్ల కదలిక, వెన్నునొప్పి నివారణ & స్ట్రోక్ రికవరీ థెరపీ.",
      homePhysioTag: "MIAP సర్టిఫైడ్ · ₹800 విజిట్",
      videoConsult: "వీడియో కన్సల్టేషన్",
      videoConsultSub: "AI సారాంశంతో 60 సెకన్లలో స్పెషలిస్ట్ డాక్టర్‌తో మాట్లాడండి.",
      videoConsultTag: "తక్షణ HD కనెక్ట్",
      pmjay: "ఆయుష్మాన్ భారత్ ఉచిత బుకింగ్",
      pmjaySub: "ప్రభుత్వ ఆయుష్మాన్ భారత్ ₹5 లక్షల ఉచిత కవరేజ్.",
      pmjayTag: "పూర్తిగా ఉచితం",
      aiReports: "AI నివేదికలు & విశ్లేషణలు",
      aiReportsSub: "సంక్లిష్ట ల్యాబ్ నివేదికల సరళమైన అనువాదం.",
      aiReportsTag: "నెక్స్ట్‌జెన్ లిక్విడ్ AI",
      requesting: "అభ్యర్థిస్తోంది...",
    },
    bookings: {
      title: "ఇటీవలి బుకింగ్‌లు",
      loading: "లోడ్ అవుతోంది...",
      noBookings: "ఇటీవలి బుకింగ్‌లు కనుగొనబడలేదు.",
      bookFirst: "మీ మొదటి సేవను బుక్ చేసుకోండి",
      viewAllHistory: "అన్ని బుకింగ్‌ల చరిత్రను చూడండి",
      trackPhlebo: "ఫ్లెబోను ట్రాక్ చేయండి",
      quickReorder: "త్వరిత రీ-ఆర్డర్",
      cancel: "రద్దు చేయండి",
    },
    abha: {
      title: "ABHA ఆరోగ్య రికార్డులు",
      linked: "ABHA అనుసంధానించబడింది:",
      synced: "మీ ఆరోగ్య రికార్డులు ABDMతో సింక్ చేయబడ్డాయి.",
      notLinkedDesc: "ఏదైనా ABDM-నమోదిత సౌకర్యం నుండి మీ పూర్తి ఆరోగ్య చరిత్రను పొందడానికి మీ ABHAని లింక్ చేయండి.",
      manageBtn: "ABHA ఖాతాను నిర్వహించండి",
    },
    reorderModal: {
      title: "త్వరిత పునఃఆర్డర్ నిర్ధారణ",
      subtitle: "1 క్లిక్‌తో మీ గత పరీక్ష ప్యాకేజీ లేదా ప్రిస్క్రిప్షన్ ఆర్డర్‌ను మళ్లీ బుక్ చేసుకోండి:",
      estimatedPrice: "అంచనా వేసిన ధర:",
      cancel: "రద్దు చేయండి",
      confirm: "నిర్ధారించండి & మళ్లీ ఆర్డర్ చేయండి",
      processing: "ప్రాసెస్ అవుతోంది...",
    },
  },

  hi: {
    welcome: "स्वागत है",
    greeting: "यहाँ आज के लिए आपका स्वास्थ्य अवलोकन है",
    bookTest: "सेवा बुक करें",
    familyCaregiverSwitcher: "पारिवारिक देखभालकर्ता स्विचर",
    members: "सदस्य",
    noFamilyMembers: "अभी तक कोई पारिवारिक सदस्य नहीं जोड़ा गया है। प्रोफाइल बदलने के लिए नीचे पारिवारिक सदस्य अनुभाग में जोड़ें।",
    addFamilyHint: "परिवार का सदस्य जोड़ें",
    self: "स्वयं",
    emergencySOSTriage: "आपातकालीन SOS ट्राइएज",
    twentyFourSevenActive: "24/7 सक्रिय",
    sosAlertDesc: (count) => `GPS के साथ ${count} आपातकालीन संपर्कों और कॉलमेडेक्स यूनिट को त्वरित अलर्ट।`,
    triggerEmergencySOS: "आपातकालीन SOS ट्रिगर करें",
    dispatched: "भेज दिया गया!",
    cancel: "रद्द करें",
    emergencySOSBtn: "आपातकालीन SOS",
    emergencyConfirm: "आपातकालीन SOS चेतावनी: यह नजदीकी आपातकालीन डॉक्टरों और एम्बुलेंस सेवाओं को उच्च-प्राथमिकता वाला संकेत भेजेगा। आपका वर्तमान स्थान साझा किया जाएगा। क्या जारी रखें?",
    preventiveBiomarkerMatrix: "निवारक बायोमार्कर मैट्रिक्स",
    biomarkerSubtitle: "फ़ाइल पर लैब अवलोकन। नैदानिक जोखिम व्याख्या के लिए डॉक्टर समीक्षा आवश्यक है।",
    riskCompass: "जोखिम कम्पास",
    timeSeriesTrend: "समय-श्रृंखला रुझान",
    noBiomarkersTitle: "अभी तक कोई लैब बायोमार्कर दर्ज नहीं है",
    noBiomarkersBody: "अपना बायोमार्कर इतिहास और रुझान दृश्य बनाने के लिए डायग्नोस्टिक लैब टेस्ट बुक करें।",
    readingsOnFile: "फ़ाइल पर रीडिंग",
    biomarkersCount: (count) => `${count} बायोमार्कर`,
    smartMedicineCabinet: "स्मार्ट मेडिसिन कैबिनेट और रीफिल रडार",
    medicineCabinetSubtitle: "सक्रिय दवा की गोलियों, दैनिक खुराक और रीफिल तिथियों को ट्रैक करें।",
    addMedication: "दवा जोड़ें",
    noMedicationsTitle: "कैबिनेट में कोई दवा नहीं है",
    noMedicationsBody: "दैनिक खुराक और रीफिल रिमाइंडर ट्रैक करने के लिए अपनी पहली दवा जोड़ें।",
    daysSupplyRemaining: "दिनों की आपूर्ति शेष",
    pillsRemaining: "गोलियाँ शेष",
    refillNeeded: "रीफिल आवश्यक",
    dailyDosage: "दैनिक खुराक",
    reorderMeds: "सभी सक्रिय नुस्खे फिर से ऑर्डर करें",
    sampleStatusTitle: "नमूना प्रगति ट्रैक करें",
    sampleSteps: {
      pending: "संग्रह लंबित",
      collected: "एकत्रित",
      inTransit: "पारगमन में / प्राप्त",
      verified: "सत्यापित",
      sentToLab: "लैब भेजा गया",
      step1_collected: "नमूना एकत्रित",
      step2_whatsapp: "रिपोर्ट व्हाट्सएप पर डिलीवर की गई",
    },
    actionChips: {
      aiVoice: "एआई वॉयस स्क्राइब व ट्राइएज",
      drugShield: "ड्रगशील्ड एआई (80% जेनेरिक बचत)",
      phleboDemo: "फ्लेबो डिस्पैच (डेमो)",
      phleboHide: "डेमो ट्रैकर छिपाएं",
      doctorBriefing: "एआई डॉक्टर ब्रीफिंग (PDF / QR)",
    },
    rapido: {
      title: "कॉलमेडेक्स ऑन-डिमांड फ्लेबो डिस्पैच",
      sampleData: "नमूना डेटा",
      searchingSubtitle: "आपके डिलीवरी दायरे में सत्यापित फ्लेबोटोमिस्ट से जुड़ रहे हैं...",
      enRouteSubtitle: "फ्लेबोटोमिस्ट तापमान-नियंत्रित कोल्ड चेन नमूना किट के साथ रास्ते में हैं।",
      arrivedSubtitle: "फ्लेबोटोमिस्ट आपके दरवाजे पर हैं। शुरू करने के लिए स्टेरिल ओटीपी साझा करें।",
      broadcastingBadge: "अनुरोध प्रसारित किया जा रहा है",
      enRouteBadge: "फ्लेबो रास्ते में है",
      arrivedBadge: "दरवाजे पर पहुंचे",
      callPhlebo: "फ्लेबो को कॉल करें",
      whatsapp: "व्हाट्सएप",
      atDoorstep: "आपके दरवाजे पर",
      minsAway: (mins) => `~${mins} मिनट में`,
      kmAway: (km) => `${km} किमी दूर`,
      otpTitle: "यह ओटीपी फ्लेबोटोमिस्ट के साथ साझा करें",
      otpDesc: "यह सुरक्षित कोड तभी साझा करें जब फ्लेबोटोमिस्ट स्टेरिल, छेड़छाड़-रोधी वैक्यूटेनर ट्यूबों के साथ आपके दरवाजे पर पहुंचे।",
      sterileSeal: "स्टेरिल वैक्यूम सील आश्वस्त",
      steps: {
        confirmed: "पुष्टि की गई",
        search: "फ्लेबो खोज",
        enRoute: "रास्ते में",
        arrived: "आगमन",
        inLab: "नमूना लैब में",
      },
      vaccinated: "100% टीकाकरण",
      sterileKits: "स्टेरिल एकल-उपयोग किट",
      tempBox: "2°C–8°C तापमान नियंत्रित बॉक्स",
    },
    trackingRoles: {
      phlebotomist: {
        title: "कॉलमेडेक्स ऑन-डिमांड फ्लेबो डिस्पैच",
        roleName: "फ्लेबोटोमिस्ट",
        broadcastingLabel: "सत्यापित फ्लेबोटोमिस्ट",
        yourProvider: "आपके फ्लेबोटोमिस्ट",
        searchingSubtitle: "आपके डिलीवरी दायरे में सत्यापित फ्लेबोटोमिस्ट से जुड़ रहे हैं...",
        enRouteSubtitle: "फ्लेबोटोमिस्ट तापमान-नियंत्रित कोल्ड चेन नमूना किट के साथ रास्ते में हैं।",
        arrivedSubtitle: "फ्लेबोटोमिस्ट आपके दरवाजे पर हैं। शुरू करने के लिए स्टेरिल ओटीपी साझा करें।",
        enRouteBadge: "फ्लेबो रास्ते में है",
        callLabel: "फ्लेबो को कॉल करें",
        trackBtnLabel: "फ्लेबो ट्रैक करें",
        searchStep: "फ्लेबो खोज",
        finalStep: "नमूना लैब में",
        otpHeading: "दरवाजे पर नमूना सत्यापन",
        otpTitle: "यह ओटीपी फ्लेबोटोमिस्ट के साथ साझा करें",
        otpDesc: "यह सुरक्षित कोड तभी साझा करें जब फ्लेबोटोमिस्ट स्टेरिल, छेड़छाड़-रोधी वैक्यूटेनर ट्यूबों के साथ आपके दरवाजे पर पहुंचे।",
        otpAssured: "स्टेरिल वैक्यूम सील आश्वस्त",
        visitsUnit: "संग्रह",
        assignedPill: "फ्लेबोटोमिस्ट नियुक्त",
        notOnWayYet: "अभी कोई फ्लेबोटोमिस्ट रास्ते में नहीं है। आपके कलेक्टर के निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      nurse: {
        title: "लाइव होम नर्स रडार",
        roleName: "नर्स",
        broadcastingLabel: "होम नर्स",
        yourProvider: "आपकी नर्स",
        searchingSubtitle: "आपके क्षेत्र में सत्यापित होम नर्स से जुड़ रहे हैं...",
        enRouteSubtitle: "आपकी सत्यापित होम नर्स आपकी देखभाल विजिट के लिए रास्ते में हैं।",
        arrivedSubtitle: "आपकी नर्स दरवाजे पर पहुँच चुकी हैं। देखभाल शुरू करने के लिए Arrival OTP साझा करें।",
        enRouteBadge: "नर्स रास्ते में हैं",
        callLabel: "नर्स को कॉल करें",
        trackBtnLabel: "नर्स ट्रैक करें",
        searchStep: "नर्स खोज",
        finalStep: "देखभाल जारी है",
        otpHeading: "दरवाजे पर नर्स सत्यापन",
        otpTitle: "नर्स के साथ Arrival OTP साझा करें",
        otpDesc: "यह 6-अंकों का PIN केवल तभी दें जब आपकी सत्यापित नर्स आपके दरवाजे पर पहुँच जाएं।",
        otpAssured: "सत्यापित आगमन हैंडशेक",
        visitsUnit: "विजिट",
        assignedPill: "नर्स नियुक्त",
        notOnWayYet: "अभी कोई नर्स रास्ते में नहीं है। आपकी नर्स के निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      physiotherapist: {
        title: "लाइव फिजियोथेरेपी ट्रैकर",
        roleName: "फिजियोथेरेपिस्ट",
        broadcastingLabel: "फिजियोथेरेपिस्ट",
        yourProvider: "आपके फिजियोथेरेपिस्ट",
        searchingSubtitle: "आपके क्षेत्र में सत्यापित फिजियोथेरेपिस्ट से जुड़ रहे हैं...",
        enRouteSubtitle: "आपके फिजियोथेरेपिस्ट आपके होम सेशन के लिए रास्ते में हैं।",
        arrivedSubtitle: "आपके फिजियोथेरेपिस्ट पहुँच चुके हैं। सेशन शुरू करने के लिए Arrival OTP साझा करें।",
        enRouteBadge: "फिजियो रास्ते में हैं",
        callLabel: "फिजियोथेरेपिस्ट को कॉल करें",
        trackBtnLabel: "फिजियोथेरेपिस्ट ट्रैक करें",
        searchStep: "फिजियो खोज",
        finalStep: "सेशन जारी है",
        otpHeading: "दरवाजे पर फिजियो सत्यापन",
        otpTitle: "फिजियोथेरेपिस्ट के साथ Arrival OTP साझा करें",
        otpDesc: "यह 6-अंकों का PIN केवल तभी दें जब आपके सत्यापित फिजियोथेरेपिस्ट आपके दरवाजे पर पहुँच जाएं।",
        otpAssured: "सत्यापित आगमन हैंडशेक",
        visitsUnit: "सेशन",
        assignedPill: "फिजियोथेरेपिस्ट नियुक्त",
        notOnWayYet: "अभी कोई फिजियोथेरेपिस्ट रास्ते में नहीं है। उनके निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      doctor: {
        title: "डॉक्टर होम विजिट ट्रैकर",
        roleName: "डॉक्टर",
        broadcastingLabel: "होम-विजिट डॉक्टर",
        yourProvider: "आपके डॉक्टर",
        searchingSubtitle: "आपके पास उपलब्ध सत्यापित चिकित्सकों से जुड़ रहे हैं...",
        enRouteSubtitle: "आपके होम-विजिट डॉक्टर आपके स्थान की ओर आ रहे हैं।",
        arrivedSubtitle: "आपके डॉक्टर दरवाजे पर पहुँच गए हैं। परामर्श शुरू करने के लिए Arrival OTP साझा करें।",
        enRouteBadge: "डॉक्टर रास्ते में हैं",
        callLabel: "डॉक्टर को कॉल करें",
        trackBtnLabel: "डॉक्टर ट्रैक करें",
        searchStep: "डॉक्टर खोज",
        finalStep: "परामर्श",
        otpHeading: "दरवाजे पर डॉक्टर सत्यापन",
        otpTitle: "डॉक्टर के साथ Arrival OTP साझा करें",
        otpDesc: "यह 6-अंकों का PIN केवल तभी दें जब आपके सत्यापित डॉक्टर आपके दरवाजे पर पहुँच जाएं।",
        otpAssured: "सत्यापित क्लिनिकल आगमन",
        visitsUnit: "विजिट",
        assignedPill: "डॉक्टर नियुक्त",
        notOnWayYet: "अभी कोई डॉक्टर रास्ते में नहीं है। आपके डॉक्टर के निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      dietitian: {
        title: "होम डाइटीशियन ट्रैकर",
        roleName: "डाइटीशियन",
        broadcastingLabel: "डाइटीशियन",
        yourProvider: "आपके डाइटीशियन",
        searchingSubtitle: "आपके पास उपलब्ध सत्यापित डाइटीशियन से जुड़ रहे हैं...",
        enRouteSubtitle: "आपके डाइटीशियन पोषण परामर्श के लिए रास्ते में हैं।",
        arrivedSubtitle: "आपके डाइटीशियन पहुँच गए हैं। सेशन शुरू करने के लिए Arrival OTP साझा करें।",
        enRouteBadge: "डाइटीशियन रास्ते में हैं",
        callLabel: "डाइटीशियन को कॉल करें",
        trackBtnLabel: "डाइटीशियन ट्रैक करें",
        searchStep: "डाइटीशियन खोज",
        finalStep: "सेशन जारी है",
        otpHeading: "दरवाजे पर विजिट सत्यापन",
        otpTitle: "डाइटीशियन के साथ Arrival OTP साझा करें",
        otpDesc: "यह 6-अंकों का PIN केवल तभी दें जब आपके सत्यापित डाइटीशियन आपके दरवाजे पर पहुँच जाएं।",
        otpAssured: "सत्यापित आगमन हैंडशेक",
        visitsUnit: "सेशन",
        assignedPill: "डाइटीशियन नियुक्त",
        notOnWayYet: "अभी कोई डाइटीशियन रास्ते में नहीं है। उनके निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      ambulance: {
        title: "लाइव एम्बुलेंस ट्रैकर",
        roleName: "एम्बुलेंस टीम",
        broadcastingLabel: "एम्बुलेंस",
        yourProvider: "आपकी एम्बुलेंस टीम",
        searchingSubtitle: "नजदीकी आपातकालीन एम्बुलेंस को GPS अलर्ट भेज रहे हैं...",
        enRouteSubtitle: "एम्बुलेंस आपके स्थान की ओर आ रही है।",
        arrivedSubtitle: "एम्बुलेंस आपके पिकअप पॉइंट पर पहुँच गई है।",
        enRouteBadge: "एम्बुलेंस रास्ते में है",
        callLabel: "एम्बुलेंस को कॉल करें",
        trackBtnLabel: "एम्बुलेंस ट्रैक करें",
        searchStep: "एम्बुलेंस खोज",
        finalStep: "परिवहन",
        otpHeading: "पिकअप सत्यापन",
        otpTitle: "टीम के साथ Arrival OTP साझा करें",
        otpDesc: "यदि मांगा जाए तो पिकअप पर एम्बुलेंस टीम को यह कोड बताएं।",
        otpAssured: "आपातकालीन डिस्पैच सत्यापित",
        visitsUnit: "ट्रिप",
        assignedPill: "एम्बुलेंस नियुक्त",
        notOnWayYet: "अभी कोई एम्बुलेंस रास्ते में नहीं है। टीम स्वीकार करते ही लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      pharmacy_delivery: {
        title: "दवा डिलीवरी ट्रैकर",
        roleName: "डिलीवरी पार्टनर",
        broadcastingLabel: "डिलीवरी पार्टनर",
        yourProvider: "आपके डिलीवरी पार्टनर",
        searchingSubtitle: "आपके दवा ऑर्डर के लिए सत्यापित डिलीवरी पार्टनर नियुक्त कर रहे हैं...",
        enRouteSubtitle: "आपके दवा ऑर्डर के साथ डिलीवरी पार्टनर रास्ते में हैं।",
        arrivedSubtitle: "डिलीवरी पार्टनर पहुँच गए हैं। ऑर्डर लेने के लिए OTP साझा करें।",
        enRouteBadge: "डिलीवरी रास्ते में है",
        callLabel: "डिलीवरी पार्टनर को कॉल करें",
        trackBtnLabel: "डिलीवरी ट्रैक करें",
        searchStep: "पार्टनर खोज",
        finalStep: "डिलीवर हो गया",
        otpHeading: "डिलीवरी सत्यापन",
        otpTitle: "डिलीवरी OTP साझा करें",
        otpDesc: "अपना सीलबंद दवा पैकेज जांचने के बाद ही यह 6-अंकों का कोड साझा करें।",
        otpAssured: "सत्यापित सीलबंद डिलीवरी",
        visitsUnit: "डिलीवरी",
        assignedPill: "डिलीवरी नियुक्त",
        notOnWayYet: "अभी कोई डिलीवरी पार्टनर रास्ते में नहीं है। ऑर्डर भेजते ही लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
      default: {
        title: "लाइव केयर प्रोवाइडर ट्रैकर",
        roleName: "केयर प्रोवाइडर",
        broadcastingLabel: "केयर प्रोवाइडर",
        yourProvider: "आपके केयर प्रोवाइडर",
        searchingSubtitle: "आपके पास उपलब्ध सत्यापित केयर प्रोवाइडर से जुड़ रहे हैं...",
        enRouteSubtitle: "आपके केयर प्रोवाइडर आपके स्थान की ओर आ रहे हैं।",
        arrivedSubtitle: "आपके केयर प्रोवाइडर पहुँच गए हैं। शुरू करने के लिए Arrival OTP साझा करें।",
        enRouteBadge: "प्रोवाइडर रास्ते में हैं",
        callLabel: "केयर प्रोवाइडर को कॉल करें",
        trackBtnLabel: "प्रोवाइडर ट्रैक करें",
        searchStep: "प्रोवाइडर खोज",
        finalStep: "विजिट जारी है",
        otpHeading: "दरवाजे पर विजिट सत्यापन",
        otpTitle: "केयर प्रोवाइडर के साथ Arrival OTP साझा करें",
        otpDesc: "यह 6-अंकों का PIN केवल तभी दें जब आपके सत्यापित केयर प्रोवाइडर आपके दरवाजे पर पहुँच जाएं।",
        otpAssured: "सत्यापित आगमन हैंडशेक",
        visitsUnit: "विजिट",
        assignedPill: "प्रोवाइडर नियुक्त",
        notOnWayYet: "अभी कोई केयर प्रोवाइडर रास्ते में नहीं है। उनके निकलने पर लाइव ट्रैकिंग यहाँ दिखाई देगी",
      },
    },
    kpi: {
      upcoming: "आगामी अपॉइंटमेंट",
      upcomingSub: "अनुसूचित बुकिंग",
      completed: "पूर्ण की गई सेवाएँ",
      completedSub: "जीवनकाल में प्रदान की गई देखभाल",
      prescriptions: "सक्रिय नुस्खे",
      prescriptionsSub: "दैनिक दवाएं",
      records: "स्वास्थ्य रिकॉर्ड",
      recordsSub: "डायग्नोस्टिक लैब रिपोर्ट",
    },
    allottedSlots: {
      title: "स्लॉट आवंटन सूचनाएं",
      pendingCount: (count) => `${count} लंबित`,
      timeAllotted: "समय स्लॉट आवंटित",
      accept: "स्वीकार करें",
      decline: "अस्वीकार करें",
    },
    quickActions: {
      title: "त्वरित कार्य",
      subtitle: "तत्काल घर पर स्वास्थ्य सेवा और टेलीमेडिसिन",
      urgentHomeCollection: "तत्काल गृह नमूना संग्रह",
      urgentHomeCollectionSub: "15-30 मिनट में आपके दरवाजे पर प्रमाणित फ्लेबोटोमिस्ट।",
      urgentHomeCollectionTag: "मुफ्त गृह दौरा · NABL लैब",
      urgentHomeDoctor: "तत्काल गृह डॉक्टर",
      urgentHomeDoctorSub: "एमबीबीएस / एमडी चिकित्सक द्वारा शारीरिक जांच और नुस्खा।",
      urgentHomeDoctorTag: "सत्यापित चिकित्सक",
      urgentHomeNurse: "तत्काल गृह नर्स",
      urgentHomeNurseSub: "आईवी ड्रिप, घाव की पट्टी, वाइटल्स जांच और सर्जरी पश्चात देखभाल।",
      urgentHomeNurseTag: "बी.एससी नर्सिंग प्रमाणित",
      urgentPharmacy: "तत्काल दवा वितरण",
      urgentPharmacySub: "80% जेनेरिक बचत के साथ त्वरित फार्मेसी डिलीवरी।",
      urgentPharmacyTag: "45 मिनट के भीतर",
      homeDietitian: "गृह आहार विशेषज्ञ व पोषण",
      homeDietitianSub: "घर पर पोषण संबंधी ऑडिट, मधुमेह एमएनटी और आहार चार्ट।",
      homeDietitianTag: "आईडीए प्रमाणित · ₹800 दौरा",
      homePhysio: "गृह फिजियोथेरेपिस्ट",
      homePhysioSub: "जोड़ों का संचालन, रीढ़ का पुनर्वास और स्ट्रोक रिकवरी थेरेपी।",
      homePhysioTag: "एमआईएपी प्रमाणित · ₹800 दौरा",
      videoConsult: "वीडियो परामर्श",
      videoConsultSub: "एआई सारांश के साथ 60 सेकंड में विशेषज्ञ डॉक्टर से जुड़ें।",
      videoConsultTag: "त्वरित एचडी कनेक्ट",
      pmjay: "आयुष्मान भारत मुफ्त बुकिंग",
      pmjaySub: "सरकारी आयुष्मान भारत ₹5 लाख कैशलेस कवरेज।",
      pmjayTag: "पूरी तरह से मुफ्त",
      aiReports: "एआई रिपोर्ट और अंतर्दृष्टि",
      aiReportsSub: "जटिल लैब रिपोर्टों का सरल भाषा में त्वरित अनुवाद।",
      aiReportsTag: "नेक्स्टजेन लिक्विड एआई",
      requesting: "अनुरोध भेजा जा रहा है...",
    },
    bookings: {
      title: "हालिया बुकिंग्स",
      loading: "लोड हो रहा है...",
      noBookings: "कोई हालिया बुकिंग नहीं मिली।",
      bookFirst: "अपनी पहली सेवा बुक करें",
      viewAllHistory: "सभी बुकिंग का इतिहास देखें",
      trackPhlebo: "फ्लेबो ट्रैक करें",
      quickReorder: "त्वरित पुनः आदेश",
      cancel: "रद्द करें",
    },
    abha: {
      title: "आभा (ABHA) स्वास्थ्य रिकॉर्ड",
      linked: "आभा लिंक किया गया:",
      synced: "आपके स्वास्थ्य रिकॉर्ड एबीडीएम के साथ सिंक हैं।",
      notLinkedDesc: "किसी भी एबीडीएम-पंजीकृत सुविधा से अपना पूरा स्वास्थ्य इतिहास देखने के लिए अपना आभा लिंक करें।",
      manageBtn: "आभा खाता प्रबंधित करें",
    },
    reorderModal: {
      title: "त्वरित पुनः आदेश पुष्टि",
      subtitle: "1 क्लिक में अपने पिछले टेस्ट पैकेज या नुस्खे के ऑर्डर को फिर से बुक करें:",
      estimatedPrice: "अनुमानित मूल्य:",
      cancel: "रद्द करें",
      confirm: "पुष्टि करें और फिर से ऑर्डर करें",
      processing: "प्रक्रिया जारी है...",
    },
  },
};

export function resolveTrackingRoleKey(
  providerType?: string | null,
  serviceType?: string | null,
): TrackingRoleKey {
  const candidates = [providerType, serviceType]
    .map((v) => String(v || "").trim().toLowerCase())
    .filter(Boolean);
  for (const val of candidates) {
    if (val === "phlebotomist" || val === "home_collection" || val === "lab_test" || val === "phlebotomy") {
      return "phlebotomist";
    }
    if (val === "nurse" || val === "nursing" || val === "nurse_visit" || val === "nurse_care") {
      return "nurse";
    }
    if (val === "physiotherapist" || val === "physiotherapy" || val === "therapy_visit" || val === "physio") {
      return "physiotherapist";
    }
    if (val === "doctor" || val === "home_visit") {
      return "doctor";
    }
    if (val === "dietitian" || val === "nutrition") {
      return "dietitian";
    }
    if (val === "ambulance") {
      return "ambulance";
    }
    if (val === "pharmacy_delivery" || val === "pharmacy") {
      return "pharmacy_delivery";
    }
  }
  return "default";
}

export function getTrackingRoleCopy(
  translations: PatientTranslations,
  providerType?: string | null,
  serviceType?: string | null,
): TrackingRoleCopy {
  const key = resolveTrackingRoleKey(providerType, serviceType);
  return translations.trackingRoles[key] || translations.trackingRoles.default;
}
