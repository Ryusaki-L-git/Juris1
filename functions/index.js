"use strict";

const { getApps, initializeApp } = require("firebase-admin/app");
const { getFirestore } = require("firebase-admin/firestore");
const { defineSecret } = require("firebase-functions/params");
const { HttpsError, onCall } = require("firebase-functions/v2/https");
const logger = require("firebase-functions/logger");
const { isValidCounterValue } = require("./counter_validation");
const { buildCnrOnlyCaseRecord } = require("./case_record_policy");
const { isDirectCaseOwner } = require("./case_authorization_policy");

if (getApps().length === 0) {
	initializeApp();
}

const db = getFirestore();
const ecourtsApiKey = defineSecret("ECOURTS_API_KEY");
const ecourtsBaseUrl = defineSecret("ECOURTS_BASE_URL");
const cnrPattern = /^[A-Z0-9]{16}$/;
const knownProviderFields = new Set([
	"cnr_number",
	"cnr",
	"case_no",
	"case_number",
	"case_type",
	"filing_date",
	"registration_date",
	"case_status",
	"status",
	"stage_of_case",
	"stage",
	"court_name",
	"court_number_chamber",
	"court_number",
	"state_name",
	"state",
	"district_name",
	"district",
	"petitioner",
	"petitioners",
	"petitioner_names",
	"petitioner_advocate",
	"respondent",
	"respondents",
	"respondent_names",
	"respondent_advocate",
	"next_hearing_date",
	"last_hearing_date",
	"case_acts",
	"acts",
	"orders",
	"history",
]);

function isRecord(value) {
	return value !== null && typeof value === "object" && !Array.isArray(value);
}

function validateCaseId(value) {
	if (typeof value !== "string") {
		throw new HttpsError("invalid-argument", "A case identifier is required.");
	}
	const caseId = value.trim();
	if (
		caseId.length === 0 ||
		Buffer.byteLength(caseId, "utf8") > 256 ||
		caseId.includes("/") ||
		/[\u0000-\u001f\u007f]/.test(caseId) ||
		caseId === "." ||
		caseId === ".."
	) {
		throw new HttpsError("invalid-argument", "The case identifier is invalid.");
	}
	return caseId;
}

function storedCnr(caseData) {
	const values = ["cuid", "cnrNumber", "cnr"]
		.map((key) => caseData[key])
		.filter((value) => typeof value === "string" && value.trim().length > 0);
	if (values.length === 0) {
		throw new HttpsError(
			"failed-precondition",
			"This case does not have a CNR number.",
		);
	}
	const normalized = values.map((value) => value.trim().toUpperCase());
	if (normalized.some((value) => !cnrPattern.test(value))) {
		throw new HttpsError(
			"failed-precondition",
			"This case does not contain a valid 16-character CNR number.",
		);
	}
	if (new Set(normalized).size !== 1) {
		throw new HttpsError(
			"failed-precondition",
			"The stored CUID and CNR fields do not match.",
		);
	}
	return normalized[0];
}
function assertCloudPlan(userSnapshot) {
	const subscription = userSnapshot.exists
		? userSnapshot.data().subscription
		: null;
	if (!isRecord(subscription) || subscription.tier !== "cloud_subscriber") {
		throw new HttpsError(
			"failed-precondition",
			"eCourts refresh requires a Cloud Subscriber plan.",
		);
	}
}

async function readAuthorizationDocuments(
	uid,
	caseData,
	transaction,
	authEmail,
	emailVerified,
) {
	const userRef = db.collection("users").doc(uid);
	const userRead = transaction ? transaction.get(userRef) : userRef.get();
	const teamId = typeof caseData.teamId === "string" ? caseData.teamId.trim() : "";

	if (teamId.length === 0 || teamId.includes("/")) {
		return { userSnapshot: await userRead, teamSnapshot: null, memberSnapshots: [] };
	}

	const teamRef = db.collection("teams").doc(teamId);
	const membersRef = teamRef.collection("members");
	const memberRef = membersRef.doc(uid);
	const teamRead = transaction ? transaction.get(teamRef) : teamRef.get();
	const memberRead = transaction ? transaction.get(memberRef) : memberRef.get();
	const memberReads = [memberRead];
	if (emailVerified && typeof authEmail === "string" && authEmail.trim()) {
		const emailQuery = membersRef
			.where("email", "==", authEmail.trim().toLowerCase())
			.where("isActive", "==", true);
		memberReads.push(transaction ? transaction.get(emailQuery) : emailQuery.get());
	}
	const [userSnapshot, teamSnapshot, ...memberResults] = await Promise.all([
		userRead,
		teamRead,
		...memberReads,
	]);
	const memberSnapshots = [];
	for (const memberResult of memberResults) {
		if (Array.isArray(memberResult.docs)) {
			memberSnapshots.push(...memberResult.docs);
		} else {
			memberSnapshots.push(memberResult);
		}
	}
	return { userSnapshot, teamSnapshot, memberSnapshots };
}

function isAuthorizedCaseUser(uid, caseData, teamSnapshot, memberSnapshots) {
	// ownerUid is canonical whenever present. A stale legacy userId
	// must not grant access to another advocate's original private record.
	if (isDirectCaseOwner(uid, caseData)) {
		return true;
	}

	// Non-team assigned cases may be accessed by the assigned user.
	if (!teamSnapshot?.exists) {
		return caseData.assignedTo === uid ||
			caseData.assignedUserUid === uid;
	}

	if (teamSnapshot.data().isActive === false) {
		return false;
	}

	const team = teamSnapshot.data();

	// Team owner always has access to team cases.
	if (team.ownerId === uid) {
		return true;
	}

	// For team cases, only the actively assigned member gets access.
	const isAssigned =
		caseData.assignedTo === uid ||
		caseData.assignedUserUid === uid;

	if (!isAssigned) {
		return false;
	}

	// The assigned user must still be an active team member.
	return memberSnapshots.some(
		(memberSnapshot) =>
			memberSnapshot.exists &&
			memberSnapshot.data().isActive !== false,
	);
}

function providerText(value, fieldName) {
	if (value === null || value === undefined) return null;
	if (typeof value !== "string" && typeof value !== "number") {
		throw new HttpsError(
			"data-loss",
			"The eCourts provider returned an unexpected response.",
		);
	}
	const text = String(value).trim();
	return text.length === 0 ? null : text;
}

function firstProviderValue(data, keys) {
	for (const key of keys) {
		if (data[key] !== null && data[key] !== undefined && data[key] !== "") {
			return data[key];
		}
	}
	return null;
}

function providerStringList(value) {
	if (value === null || value === undefined) return [];
	const values = Array.isArray(value) ? value : [value];
	return values
		.map((item) => providerText(item, "list"))
		.filter((item) => item !== null);
}

function mapOrders(value) {
	if (value === null || value === undefined) return [];
	if (!Array.isArray(value)) {
		throw new HttpsError(
			"data-loss",
			"The eCourts provider returned an unexpected response.",
		);
	}
	return value.filter(isRecord).map((item) => ({
		date: providerText(
			firstProviderValue(item, ["date", "order_date", "hearing_date"]),
			"orders.date",
		),
		detail: providerText(
			firstProviderValue(item, ["detail", "business", "description"]),
			"orders.detail",
		),
	}));
}

function mapProviderResponse(payload, cnr) {
	if (!isRecord(payload)) {
		throw new HttpsError(
			"data-loss",
			"The eCourts provider returned an unexpected response.",
		);
	}
	const data = Object.hasOwn(payload, "data") ? payload.data : payload;
	if (!isRecord(data) || !Object.keys(data).some((key) => knownProviderFields.has(key))) {
		throw new HttpsError(
			"data-loss",
			"The eCourts provider returned an unexpected response.",
		);
	}

	const returnedCnr = providerText(firstProviderValue(data, ["cnr_number", "cnr"]), "cnr");
	if (returnedCnr !== null && returnedCnr.toUpperCase() !== cnr) {
		throw new HttpsError(
			"data-loss",
			"The eCourts provider returned a different case identifier.",
		);
	}

	return {
		cnr,
		case_number: providerText(firstProviderValue(data, ["case_no", "case_number"]), "case_number"),
		case_type: providerText(data.case_type, "case_type"),
		filing_date: providerText(data.filing_date, "filing_date"),
		registration_date: providerText(data.registration_date, "registration_date"),
		status: providerText(firstProviderValue(data, ["case_status", "status"]), "status"),
		stage_of_case: providerText(firstProviderValue(data, ["stage_of_case", "stage"]), "stage_of_case"),
		court_name: providerText(data.court_name, "court_name"),
		court_number: providerText(firstProviderValue(data, ["court_number_chamber", "court_number"]), "court_number"),
		state: providerText(firstProviderValue(data, ["state_name", "state"]), "state"),
		district: providerText(firstProviderValue(data, ["district_name", "district"]), "district"),
		petitioner_names: providerStringList(firstProviderValue(data, ["petitioner", "petitioners", "petitioner_names"])),
		respondent_names: providerStringList(firstProviderValue(data, ["respondent", "respondents", "respondent_names"])),
		petitioner_advocate: providerText(data.petitioner_advocate, "petitioner_advocate"),
		respondent_advocate: providerText(data.respondent_advocate, "respondent_advocate"),
		next_hearing_date: providerText(data.next_hearing_date, "next_hearing_date"),
		last_hearing_date: providerText(data.last_hearing_date, "last_hearing_date"),
		orders: mapOrders(firstProviderValue(data, ["orders", "history"])),
		acts: providerStringList(firstProviderValue(data, ["case_acts", "acts"])),
		retrieved_at: new Date().toISOString(),
		provider: "ecourtsindia",
	};
}

async function fetchFromECourts(cnr) {
	const apiKey = ecourtsApiKey.value().trim();
	const configuredBaseUrl = ecourtsBaseUrl.value().trim().replace(/\/+$/, "");
	if (!apiKey || !configuredBaseUrl) {
		throw new HttpsError(
			"failed-precondition",
			"The eCourts provider is not configured.",
		);
	}

	let url;
	try {
		const baseUrl = new URL(configuredBaseUrl);
		if (
			baseUrl.protocol !== "https:" ||
			baseUrl.username ||
			baseUrl.password ||
			baseUrl.search ||
			baseUrl.hash
		) {
			throw new Error("Invalid base URL");
		}
		url = `${configuredBaseUrl}/v1/cases/cnr/${encodeURIComponent(cnr)}`;
	} catch (_) {
		throw new HttpsError(
			"failed-precondition",
			"The eCourts provider is not configured correctly.",
		);
	}

	let response;
	try {
		response = await fetch(url, {
			method: "GET",
			headers: { "x-api-key": apiKey, Accept: "application/json" },
			signal: AbortSignal.timeout(20000),
			redirect: "error",
		});
	} catch (error) {
		if (error?.name === "TimeoutError" || error?.name === "AbortError") {
			logger.warn("eCourts provider request timed out.");
			throw new HttpsError("deadline-exceeded", "The eCourts provider timed out.");
		}
		logger.warn("eCourts provider could not be reached.");
		throw new HttpsError("unavailable", "The eCourts provider is unavailable.");
	}

	if (response.status === 404) {
		throw new HttpsError("not-found", "The case was not found in eCourts.");
	}
	if (response.status === 400) {
		throw new HttpsError("invalid-argument", "The eCourts provider rejected this CNR.");
	}
	if (response.status === 401 || response.status === 403) {
		logger.error("eCourts provider rejected server authentication.");
		throw new HttpsError("failed-precondition", "The eCourts provider rejected its configured credentials.");
	}
	if (response.status === 429) {
		throw new HttpsError("resource-exhausted", "The eCourts provider rate limit was reached.");
	}
	if (response.status >= 500) {
		logger.warn("eCourts provider returned a server error.");
		throw new HttpsError("unavailable", "The eCourts provider is unavailable.");
	}
	if (response.status !== 200) {
		throw new HttpsError("unavailable", "The eCourts provider could not complete the request.");
	}

	let payload;
	try {
		payload = await response.json();
	} catch (_) {
		throw new HttpsError("data-loss", "The eCourts provider returned malformed JSON.");
	}
	return mapProviderResponse(payload, cnr);
}

// Legacy callable deliberately retained as a fail-closed compatibility response.
// All Smart Refresh execution must pass through the LED gateway, which owns
// rate limiting, per-case locks, token debit/refund, provider polling, and
// persistence authorization. Leaving a direct provider callable active would
// let older clients bypass those shared controls.
exports.refreshCaseFromECourts = onCall(
  { region: "us-central1", timeoutSeconds: 15 },
  async (request) => {
    if (!request.auth) {
      throw new HttpsError("unauthenticated", "Sign in to refresh a case.");
    }
    throw new HttpsError(
      "failed-precondition",
      "This legacy refresh endpoint is disabled. Update LED to use Smart Backend refresh.",
    );
  },
);

// LED User ID allocation (server-authoritative year).
//
// Reuses the existing Firebase Functions v2 + firebase-admin infrastructure.
// This is LOCAL SOURCE ONLY. It is not deployed in this run. Deployment
// requires Firebase Blaze billing, a successful `firebase deploy --only
// functions`, and client-side wiring (firebase_functions package + a call
// to this function instead of the client-side transaction).
//
// Contract (Option A): single global sequence, year suffix from server time,
// numeric component zero-padded to 4 digits but allowed to grow beyond 4.
// ─────────────────────────────────────────────────────────────────────────────
exports.allocateLedId = onCall(
	{
		region: "us-central1",
		timeoutSeconds: 60,
	},
	async (request) => {
		if (!request.auth) {
			throw new HttpsError("unauthenticated", "Sign in to complete your profile.");
		}
		const uid = request.auth.uid;
		const serverYear = new Date().getFullYear();

		try {
			const result = await db.runTransaction(async (transaction) => {
				const userRef = db.collection("users").doc(uid);
				const userSnap = await transaction.get(userRef);
				const existing = userSnap.exists ? userSnap.data() : null;

				const storedLedId =
					typeof existing?.ledId === "string" ? existing.ledId.trim() : "";

				// Reuse path: preserve exact ID, no counter increment.
				if (storedLedId.length > 0) {
					const name =
						typeof existing?.name === "string" ? existing.name.trim() : "";
					if (name.length === 0) {
						throw new HttpsError(
							"failed-precondition",
							"Profile name is required before an LED ID can be assigned.",
						);
					}
					const advocateType =
						typeof existing?.advocateType === "string"
							? existing.advocateType.trim()
							: "";

					const directoryRef = db.collection("led_id_directory").doc(storedLedId);
					const directorySnap = await transaction.get(directoryRef);
					if (directorySnap.exists) {
						const ownerUid = directorySnap.data()?.uid;
						if (typeof ownerUid === "string" && ownerUid !== uid) {
							throw new HttpsError(
								"permission-denied",
								"The LED directory entry for this ID is owned by another account.",
							);
						}
					}

					transaction.set(
						directoryRef,
						{
							uid: uid,
							ledId: storedLedId,
							name: name,
							advocateType: advocateType,
							profileCompleted: true,
							updatedAt: new Date(),
						},
						{ merge: true },
					);

					transaction.set(
						userRef,
						{ ledId: storedLedId, profileCompleted: true, updatedAt: new Date() },
						{ merge: true },
					);

					return { ledId: storedLedId, created: false };
				}

				// H3: validate required profile fields BEFORE counter allocation.
				const name =
					typeof existing?.name === "string" ? existing.name.trim() : "";
				if (name.length === 0) {
					throw new HttpsError(
						"failed-precondition",
						"Profile name is required before an LED ID can be assigned.",
					);
				}
				const advocateType =
					typeof existing?.advocateType === "string"
						? existing.advocateType.trim()
						: "";

				const counterRef = db.collection("metadata").doc("counters");
				const counterSnap = await transaction.get(counterRef);
				const rawCount = counterSnap.exists ? counterSnap.data().userCount : 0;

				// M5: reject invalid counter state; do not truncate or normalize.
				if (!isValidCounterValue(rawCount)) {
					throw new HttpsError(
						"failed-precondition",
						"The LED ID counter is in an invalid state.",
					);
				}

				const nextCount = rawCount + 1;
				const padded = String(nextCount).padStart(4, "0");
				const ledId = `${padded}-${serverYear}`;

				transaction.set(
					counterRef,
					{ userCount: nextCount, updatedAt: new Date() },
					{ merge: true },
				);

				transaction.set(
					userRef,
					{ ledId: ledId, profileCompleted: true, updatedAt: new Date() },
					{ merge: true },
				);

				transaction.set(
					db.collection("led_id_directory").doc(ledId),
					{
						uid: uid,
						ledId: ledId,
						name: name,
						advocateType: advocateType,
						profileCompleted: true,
						updatedAt: new Date(),
					},
					{ merge: true },
				);

				return { ledId: ledId, created: true };
			});

			return result;
		} catch (error) {
			if (error instanceof HttpsError) throw error;
			logger.error("LED ID allocation failed during an internal operation.");
			throw new HttpsError("internal", "Unable to allocate an LED ID.");
		}
	},
);


// Create a separate, private-by-default case registration for the recipient.
// CNR identifies the court case; it is not a shared workspace or permission.
exports.transferCaseToAdvocate = onCall(
	{
		region: "us-central1",
		timeoutSeconds: 60,
	},
	async (request) => {
		if (!request.auth) {
			throw new HttpsError("unauthenticated", "Sign in to transfer a case.");
		}
		const sourceUid = request.auth.uid;
		await requireNotRestricted(sourceUid);
		const targetUid =
			typeof request.data?.targetLawyerId === "string"
				? request.data.targetLawyerId.trim()
				: "";
		if (!targetUid || targetUid.length > 128 || targetUid.includes("/")) {
			throw new HttpsError("invalid-argument", "A valid recipient account is required.");
		}
		if (targetUid === sourceUid) {
			throw new HttpsError("invalid-argument", "Choose a different recipient.");
		}

		const sourceRef = db.collection("cases").doc(caseId);
		const targetUserRef = db.collection("users").doc(targetUid);
		try {
			return await db.runTransaction(async (transaction) => {
				const [sourceSnap, targetUserSnap] = await Promise.all([
					transaction.get(sourceRef),
					transaction.get(targetUserRef),
				]);
				if (!sourceSnap.exists) {
					throw new HttpsError("not-found", "The source case was not found.");
				}
				const source = sourceSnap.data();
				const sourceOwnerUid =
					typeof source.ownerUid === "string" ? source.ownerUid : source.userId;
				if (sourceOwnerUid !== sourceUid) {
					throw new HttpsError("permission-denied", "You cannot transfer this case.");
				}
				if (!targetUserSnap.exists) {
					throw new HttpsError("not-found", "The recipient account was not found.");
				}
				const targetData = targetUserSnap.data();
				const targetLedId =
					typeof targetData.ledId === "string" ? targetData.ledId.trim() : "";
				if (!/^\d{4,}-\d{4}$/.test(targetLedId)) {
					throw new HttpsError(
						"failed-precondition",
						"The recipient must have a completed LED ID before receiving a case.",
					);
				}
				const targetDirectoryRef = db.collection("led_id_directory").doc(targetLedId);
				const targetDirectorySnap = await transaction.get(targetDirectoryRef);
				if (
					!targetDirectorySnap.exists ||
					targetDirectorySnap.data()?.uid !== targetUid ||
					targetDirectorySnap.data()?.profileCompleted !== true
				) {
					throw new HttpsError("permission-denied", "The recipient LED ID could not be verified.");
				}
				const cnr = storedCnr(source);
				const registryRef = targetUserRef.collection("case_cuid_registry").doc(cnr);
				const registrySnap = await transaction.get(registryRef);
				if (registrySnap.exists) {
					const registeredCaseId = registrySnap.data()?.caseId;
					if (typeof registeredCaseId !== "string" || !registeredCaseId.trim()) {
						throw new HttpsError("failed-precondition", "The recipient CNR registry requires migration.");
					}
					const registeredCaseRef = db.collection("cases").doc(registeredCaseId);
					const registeredCaseSnap = await transaction.get(registeredCaseRef);
					if (!registeredCaseSnap.exists) {
						throw new HttpsError("failed-precondition", "The recipient CNR registry points to a missing case record.");
					}
					const registeredCase = registeredCaseSnap.data();
					if ((registeredCase.ownerUid ?? registeredCase.userId) !== targetUid || storedCnr(registeredCase) !== cnr) {
						throw new HttpsError("failed-precondition", "The recipient CNR registry does not match its case record.");
					}
					return { caseId: registeredCaseId, created: false, cuid: cnr };
				}
				const targetCases = db.collection("cases")
					.where("ownerUid", "==", targetUid)
					.where("cuid", "==", cnr)
					.limit(1);
				const legacyTargetCases = db.collection("cases")
					.where("userId", "==", targetUid)
					.where("cnrNumber", "==", cnr)
					.limit(50);
				const [existing, legacyExisting] = await Promise.all([
					transaction.get(targetCases),
					transaction.get(legacyTargetCases),
				]);
				const legacyDuplicate = legacyExisting.docs.find((doc) => {
					const data = doc.data();
					// Old transfer code could change userId while leaving ownerUid
					// on the source record. Do not mistake that for recipient ownership.
					if (typeof data.ownerUid === "string" && data.ownerUid !== targetUid) return false;
					return storedCnr(data) === cnr;
				});
				const duplicate = !existing.empty ? existing.docs[0] : legacyDuplicate ?? null;
				if (duplicate) {
					const duplicateData = duplicate.data();
					if ((duplicateData.ownerUid ?? duplicateData.userId) !== targetUid || storedCnr(duplicateData) !== cnr) {
						throw new HttpsError("failed-precondition", "The existing recipient case requires migration.");
					}
					transaction.create(registryRef, { uid: targetUid, cuid: cnr, caseId: duplicate.id, updatedAt: new Date() });
					return { caseId: duplicate.id, created: false, cuid: cnr };
				}
				// The cloud registration is only CNR + minimum ownership/sync metadata.
				// Recipient private case fields are created locally and are never copied.
				const recipientCaseRef = db.collection("cases").doc();
				const recipientRecord = buildCnrOnlyCaseRecord({
					ownerUid: targetUid,
					ownerLedId: targetLedId,
					cnr,
					now: new Date(),
				});
				transaction.create(recipientCaseRef, recipientRecord);
				transaction.create(registryRef, { uid: targetUid, cuid: cnr, caseId: recipientCaseRef.id, updatedAt: new Date() });
				return { caseId: recipientCaseRef.id, created: true, cuid: cnr };
			});
		} catch (error) {
			if (error instanceof HttpsError) throw error;
			logger.error("Case transfer failed.");
			throw new HttpsError("internal", "Unable to create the recipient's independent case record.");
		}
	},
);


const { resolveEntitlements } = require("./entitlement_engine");

exports.getMyEntitlements = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) {
		throw new HttpsError("unauthenticated", "Sign in required.");
	}
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const snap = await db.collection("subscriptions").doc(uid).get();
	const subscription = snap.exists ? snap.data() : null;
	const entitlements = resolveEntitlements(subscription);
	return { uid, entitlements };
});
const { INDIVIDUAL_PLANS, TEAM_PLANS, CATALOGUE_VERSION, validatePlanId, catalogue } =
	require("./subscription_catalogue");

// Owner UID is configured via environment; never hardcoded. Future role
// support can extend this single trusted check.
function isOwner(uid) {
	const ownerUid = (process.env.L_NEXUS_OWNER_UID || "").trim();
	if (!ownerUid || !uid) return false;
	return uid === ownerUid;
}

// Public catalogue read (no auth required). Server is authoritative.
exports.getSubscriptionCatalogue = onCall({ cors: true }, async () => {
	return catalogue();
});

// Authenticated: read the caller's own subscription document.
exports.getMySubscription = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) {
		throw new HttpsError("unauthenticated", "Sign in required.");
	}
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const snap = await db.collection("subscriptions").doc(uid).get();
	if (!snap.exists) {
		return { uid, subscription: null };
	}
	return { uid, subscription: snap.data() };
});

// Admin-only: validate a plan id (owner authorization enforced server-side).
exports.validateSubscriptionPlan = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) {
		throw new HttpsError("unauthenticated", "Sign in required.");
	}
	if (!isOwner(request.auth.uid)) {
		throw new HttpsError("permission-denied", "L Nexus owner authorization required.");
	}
	const { planId, audience } = request.data || {};
	const result = validatePlanId(planId, audience === "team" ? "team" : "individual");
	if (!result.ok) {
		throw new HttpsError("invalid-argument", result.reason);
	}
	return { ok: true, plan: result.plan };
});


// ---- Quotations & enterprise (Phase 2B) ----
const {
	QUOTE_STATES,
	canTransition,
	validateIndividualRequest,
	validateChamberRequest,
	validateEnterpriseEnquiry,
	canTransitionEnquiry,
	isValidEnquiryState,
} = require("./quotations");

function nowTs() { return new Date(); }

exports.submitIndividualQuoteRequest = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const v = validateIndividualRequest(request.data || {});
	if (!v.ok) throw new HttpsError("invalid-argument", v.errors.join(","));
	const ref = db.collection("quotations").doc();
	const data = {
		customerUid: uid,
		type: "individual",
		status: "requested",
		requested: {
			storageGb: Number(request.data.storageGb) || 0,
			caseTokens: Number(request.data.caseTokens) || 0,
			jurisCredits: Number(request.data.jurisCredits) || 0,
			durationMonths: request.data.durationMonths || null,
			additionalRequirements: request.data.additionalRequirements || null,
		},
		createdAt: nowTs(),
		updatedAt: nowTs(),
		transitionHistory: [{ from: null, to: "requested", actorUid: uid, at: nowTs(), reason: "customer_request" }],
		approvedTerms: null,
		quoteVersion: 1,
	};
	await ref.set(data);
	return { quoteId: ref.id, status: "requested" };
});

exports.submitChamberQuoteRequest = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const v = validateChamberRequest(request.data || {});
	if (!v.ok) throw new HttpsError("invalid-argument", v.errors.join(","));
	const ref = db.collection("quotations").doc();
	const data = {
		customerUid: uid,
		type: "chamber",
		status: "requested",
		requested: {
			chamberName: request.data.chamberName || null,
			members: Number(request.data.members) || 0,
			sharedStorageGb: Number(request.data.sharedStorageGb) || 0,
			sharedCaseTokens: Number(request.data.sharedCaseTokens) || 0,
			sharedJurisCredits: Number(request.data.sharedJurisCredits) || 0,
			memberAllocations: request.data.memberAllocations || null,
			additionalRequirements: request.data.additionalRequirements || null,
		},
		createdAt: nowTs(),
		updatedAt: nowTs(),
		transitionHistory: [{ from: null, to: "requested", actorUid: uid, at: nowTs(), reason: "customer_request" }],
		approvedTerms: null,
		quoteVersion: 1,
	};
	await ref.set(data);
	return { quoteId: ref.id, status: "requested" };
});

exports.submitEnterpriseEnquiry = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const v = validateEnterpriseEnquiry(request.data || {});
	if (!v.ok) throw new HttpsError("invalid-argument", v.errors.join(","));
	const ref = db.collection("enterprise_enquiries").doc();
	const data = {
		customerUid: uid,
		firmName: String(request.data.firmName).trim(),
		contactInfo: request.data.contactInfo || null,
		memberCount: Number(request.data.memberCount),
		storageGb: Number(request.data.storageGb),
		caseTokens: Number(request.data.caseTokens),
		jurisCredits: Number(request.data.jurisCredits),
		additionalRequirements: request.data.additionalRequirements || null,
		status: "submitted",
		createdAt: nowTs(),
		updatedAt: nowTs(),
	};
	await ref.set(data);
	return { enquiryId: ref.id, status: "submitted" };
});

exports.listMyQuotations = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const snap = await db.collection("quotations").where("customerUid", "==", uid).orderBy("createdAt", "desc").limit(50).get();
	return { quotations: snap.docs.map((d) => ({ id: d.id, ...d.data() })) };
});

exports.getMyQuotation = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const snap = await db.collection("quotations").doc(quoteId).get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (data.customerUid !== uid) throw new HttpsError("permission-denied", "Not your quotation.");
	return { quotation: { id: snap.id, ...data } };
});

exports.acceptQuotation = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	let result;
	await db.runTransaction(async (txn) => {
		const snap = await txn.get(ref);
		if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
		const data = snap.data();
		if (data.customerUid !== uid) throw new HttpsError("permission-denied", "Not your quotation.");
		if (!canTransition(data.status, "accepted")) throw new HttpsError("failed-precondition", "Cannot accept in current state.");
		if (data.expiryAt) {
			const expiry = data.expiryAt.toDate ? data.expiryAt.toDate() : new Date(data.expiryAt);
			if (expiry.getTime() < Date.now()) throw new HttpsError("failed-precondition", "Quotation has expired.");
		}
		txn.update(ref, {
			status: "accepted",
			updatedAt: nowTs(),
			transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "accepted", actorUid: uid, at: nowTs(), reason: "customer_accept" }]),
		});
		result = { quoteId, status: "accepted" };
	});
	return result;
});

exports.declineQuotation = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	let result;
	await db.runTransaction(async (txn) => {
		const snap = await txn.get(ref);
		if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
		const data = snap.data();
		if (data.customerUid !== uid) throw new HttpsError("permission-denied", "Not your quotation.");
		if (!canTransition(data.status, "rejected")) throw new HttpsError("failed-precondition", "Cannot decline in current state.");
		txn.update(ref, {
			status: "rejected",
			updatedAt: nowTs(),
			transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "rejected", actorUid: uid, at: nowTs(), reason: "customer_decline" }]),
		});
		result = { quoteId, status: "rejected" };
	});
	return result;
});

function requireOwner(request) {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const ownerUid = (process.env.L_NEXUS_OWNER_UID || "").trim();
	if (!ownerUid || request.auth.uid !== ownerUid) throw new HttpsError("permission-denied", "L Nexus owner authorization required.");
}

exports.adminListEnquiries = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const snap = await db.collection("enterprise_enquiries").orderBy("createdAt", "desc").limit(100).get();
	return { enquiries: snap.docs.map((d) => ({ id: d.id, ...d.data() })) };
});

exports.adminUpdateEnquiryStatus = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { enquiryId, status } = request.data || {};
	if (!enquiryId || typeof enquiryId !== "string") throw new HttpsError("invalid-argument", "enquiryId required");
	if (!isValidEnquiryState(status)) throw new HttpsError("invalid-argument", "invalid status");
	const ref = db.collection("enterprise_enquiries").doc(enquiryId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Enquiry not found.");
	const data = snap.data();
	if (!canTransitionEnquiry(data.status || "submitted", status)) throw new HttpsError("failed-precondition", "Invalid enquiry status transition.");
	const batch = db.batch();
	batch.update(ref, { status, updatedAt: nowTs() });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "update_enquiry_status", targetId: enquiryId, at: nowTs(), details: { from: data.status, to: status } });
	await batch.commit();
	return { enquiryId, status };
});

exports.adminListQuotations = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const snap = await db.collection("quotations").orderBy("createdAt", "desc").limit(100).get();
	return { quotations: snap.docs.map((d) => ({ id: d.id, ...d.data() })) };
});

exports.adminCreateDraft = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId, approvedTerms } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	if (!approvedTerms || typeof approvedTerms !== "object") throw new HttpsError("invalid-argument", "approvedTerms required");
	if (typeof approvedTerms.pricePaise !== "number" || !Number.isInteger(approvedTerms.pricePaise) || approvedTerms.pricePaise < 0) throw new HttpsError("invalid-argument", "pricePaise must be non-negative integer");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (data.status !== "requested" && data.status !== "under_review") throw new HttpsError("failed-precondition", "Can only draft from requested/under_review.");
	await ref.update({
		status: "draft",
		approvedTerms,
		updatedAt: nowTs(),
		transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "draft", actorUid: request.auth.uid, at: nowTs(), reason: "admin_draft" }]),
	});
	await db.collection("admin_audit_log").add({ actorUid: request.auth.uid, action: "create_draft", targetId: quoteId, at: nowTs(), details: { pricePaise: approvedTerms.pricePaise } });
	return { quoteId, status: "draft" };
});

exports.adminApproveQuotation = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (!canTransition(data.status, "approved")) throw new HttpsError("failed-precondition", "Cannot approve in current state.");
	const batch = db.batch();
	batch.update(ref, {
		status: "approved",
		approvedAt: nowTs(),
		approvedBy: request.auth.uid,
		updatedAt: nowTs(),
		transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "approved", actorUid: request.auth.uid, at: nowTs(), reason: "admin_approve" }]),
	});
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "approve_quotation", targetId: quoteId, at: nowTs() });
	await batch.commit();
	return { quoteId, status: "approved" };
});

exports.adminSendQuotation = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (!canTransition(data.status, "sent")) throw new HttpsError("failed-precondition", "Cannot send in current state.");
	const expiry = data.expiryAt || new Date(Date.now() + 30 * 24 * 60 * 60 * 1000);
	const batch = db.batch();
	batch.update(ref, {
		status: "sent",
		sentAt: nowTs(),
		expiryAt: expiry,
		updatedAt: nowTs(),
		transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "sent", actorUid: request.auth.uid, at: nowTs(), reason: "admin_send" }]),
	});
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "send_quotation", targetId: quoteId, at: nowTs() });
	await batch.commit();
	return { quoteId, status: "sent" };
});

exports.adminRejectQuotation = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId, reason } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (!canTransition(data.status, "rejected")) throw new HttpsError("failed-precondition", "Cannot reject in current state.");
	const batch = db.batch();
	batch.update(ref, {
		status: "rejected",
		updatedAt: nowTs(),
		transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "rejected", actorUid: request.auth.uid, at: nowTs(), reason: reason || "admin_reject" }]),
	});
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "reject_quotation", targetId: quoteId, at: nowTs() });
	await batch.commit();
	return { quoteId, status: "rejected" };
});


exports.adminCancelQuotation = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const data = snap.data();
	if (!canTransition(data.status, "cancelled")) throw new HttpsError("failed-precondition", "Cannot cancel in current state.");
	const batch = db.batch();
	batch.update(ref, {
		status: "cancelled",
		updatedAt: nowTs(),
		transitionHistory: (data.transitionHistory || []).concat([{ from: data.status, to: "cancelled", actorUid: request.auth.uid, at: nowTs(), reason: "admin_cancel" }]),
	});
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "cancel_quotation", targetId: quoteId, at: nowTs() });
	await batch.commit();
	return { quoteId, status: "cancelled" };
});

// Scheduled expiration of sent quotations past their expiryAt.
// Requires Cloud Scheduler to be enabled in the Firebase project.
const { onSchedule } = require("firebase-functions/v2/scheduler");
exports.expireQuotationsScheduled = onSchedule("every 60 minutes", async () => {
	const now = new Date();
	const snap = await db.collection("quotations").where("status", "==", "sent").get();
	let count = 0;
	for (const docSnap of snap.docs) {
		const data = docSnap.data();
		const expiry = data.expiryAt ? (data.expiryAt.toDate ? data.expiryAt.toDate() : new Date(data.expiryAt)) : null;
		if (expiry && expiry.getTime() < now.getTime()) {
			try {
				await db.runTransaction(async (txn) => {
					const fresh = await txn.get(docSnap.ref);
					if (!fresh.exists || fresh.data().status !== "sent") return;
					txn.update(docSnap.ref, {
						status: "expired",
						updatedAt: nowTs(),
						transitionHistory: (fresh.data().transitionHistory || []).concat([{ from: "sent", to: "expired", actorUid: "system", at: nowTs(), reason: "scheduled_expiry" }]),
					});
				});
				count++;
			} catch (e) { /* skip on conflict */ }
		}
	}
	if (count > 0) {
		// audit
	}
});
exports.adminExpireQuotations = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const now = new Date();
	const snap = await db.collection("quotations").where("status", "==", "sent").get();
	let count = 0;
	for (const docSnap of snap.docs) {
		const data = docSnap.data();
		const expiry = data.expiryAt ? (data.expiryAt.toDate ? data.expiryAt.toDate() : new Date(data.expiryAt)) : null;
		if (expiry && expiry.getTime() < now.getTime()) {
			try {
				await db.runTransaction(async (txn) => {
					const fresh = await txn.get(docSnap.ref);
					if (!fresh.exists || fresh.data().status !== "sent") return;
					txn.update(docSnap.ref, {
						status: "expired",
						updatedAt: nowTs(),
						transitionHistory: (fresh.data().transitionHistory || []).concat([{ from: "sent", to: "expired", actorUid: request.auth.uid, at: nowTs(), reason: "admin_expire" }]),
					});
				});
				count++;
			} catch (e) { /* skip on conflict */ }
		}
	}
	await db.collection("admin_audit_log").add({ actorUid: request.auth.uid, action: "expire_quotations", at: nowTs(), details: { count } });
	return { expired: count };
});

exports.adminReviseQuotation = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { quoteId, revisedTerms, revisedRequest } = request.data || {};
	if (!quoteId || typeof quoteId !== "string") throw new HttpsError("invalid-argument", "quoteId required");
	const ref = db.collection("quotations").doc(quoteId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Quotation not found.");
	const original = snap.data();
	const newRef = db.collection("quotations").doc();
	const newVersion = (original.quoteVersion || 1) + 1;
	const newDoc = {
		customerUid: original.customerUid,
		type: original.type,
		status: "draft",
		requested: (revisedRequest && typeof revisedRequest === "object") ? revisedRequest : (original.requested || {}),
		createdAt: nowTs(),
		updatedAt: nowTs(),
		predecessorQuoteId: quoteId,
		quoteVersion: newVersion,
		approvedTerms: (revisedTerms && typeof revisedTerms === "object") ? revisedTerms : (original.approvedTerms || null),
		transitionHistory: [{ from: null, to: "draft", actorUid: request.auth.uid, at: nowTs(), reason: "admin_revision" }],
	};
	if (newDoc.approvedTerms) {
		if (typeof newDoc.approvedTerms.pricePaise !== "number" || !Number.isInteger(newDoc.approvedTerms.pricePaise) || newDoc.approvedTerms.pricePaise < 0) {
			throw new HttpsError("invalid-argument", "pricePaise must be non-negative integer");
		}
	}
	const batch = db.batch();
	batch.set(newRef, newDoc);
	batch.update(ref, { supersededBy: newRef.id, updatedAt: nowTs() });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "revise_quotation", targetId: quoteId, at: nowTs(), details: { newQuoteId: newRef.id, version: newVersion } });
	await batch.commit();
	return { quoteId: newRef.id, predecessorQuoteId: quoteId, version: newVersion, status: "draft" };
});


const { validateCurrency, creditPurchasedBalance, getPurchasedBalance } = require("./purchased_balance_ledger");

exports.getPurchasedBalances = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const caseTokens = await getPurchasedBalance(db, uid, "case_tokens");
	const jurisCredits = await getPurchasedBalance(db, uid, "juris_credits");
	return { uid, caseTokens, jurisCredits };
});

// Owner-only: credit a purchased balance (future verified payment event).
// Ordinary users cannot invoke. Idempotent by idempotencyKey.
exports.adminCreditPurchasedBalance = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, currency, amount, reference, idempotencyKey } = request.data || {};
	if (!uid || typeof uid !== "string") throw new HttpsError("invalid-argument", "uid required");
	if (!validateCurrency(currency)) throw new HttpsError("invalid-argument", "invalid currency");
	if (typeof amount !== "number" || !Number.isInteger(amount) || amount <= 0) throw new HttpsError("invalid-argument", "amount must be positive integer");
	if (!reference || typeof reference !== "string") throw new HttpsError("invalid-argument", "reference required");
	if (!idempotencyKey || typeof idempotencyKey !== "string") throw new HttpsError("invalid-argument", "idempotencyKey required");
	const result = await creditPurchasedBalance(db, { uid, currency, amount, reference, actorUid: request.auth.uid, idempotencyKey });
	await db.collection("admin_audit_log").add({ actorUid: request.auth.uid, action: "credit_purchased_balance", targetId: uid, at: nowTs(), details: { currency, amount, reference, idempotencyKey, credited: result.credited } });
	return result;
});


// ---- Administration Centre (Module 3) ----
exports.adminLookupUser = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, ledId } = request.data || {};
	let targetUid = uid;
	if (!targetUid && ledId && typeof ledId === "string") {
		const dir = await db.collection("led_id_directory").doc(ledId.trim()).get();
		if (!dir.exists) throw new HttpsError("not-found", "LED ID not found.");
		targetUid = dir.data().uid;
	}
	if (!targetUid || typeof targetUid !== "string") throw new HttpsError("invalid-argument", "uid or ledId required");
	const userSnap = await db.collection("users").doc(targetUid).get();
	const subSnap = await db.collection("subscriptions").doc(targetUid).get();
	const balTokens = await db.collection("purchased_balances").doc(targetUid + "_case_tokens").get();
	const balCredits = await db.collection("purchased_balances").doc(targetUid + "_juris_credits").get();
	const restrictions = await db.collection("account_restrictions").where("uid", "==", targetUid).orderBy("createdAt", "desc").limit(10).get();
	return {
		uid: targetUid,
		profile: userSnap.exists ? { name: userSnap.data().name, email: userSnap.data().email, advocateType: userSnap.data().advocateType } : null,
		subscription: subSnap.exists ? subSnap.data() : null,
		purchasedCaseTokens: balTokens.exists ? (balTokens.data().amount || 0) : 0,
		purchasedJurisCredits: balCredits.exists ? (balCredits.data().amount || 0) : 0,
		restrictions: restrictions.docs.map((d) => ({ id: d.id, ...d.data() })),
	};
});

exports.adminSuspendAccount = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, reason, until } = request.data || {};
	if (!uid || typeof uid !== "string") throw new HttpsError("invalid-argument", "uid required");
	if (!reason || typeof reason !== "string") throw new HttpsError("invalid-argument", "reason required");
	if (uid === (process.env.L_NEXUS_OWNER_UID || "").trim()) throw new HttpsError("permission-denied", "Cannot suspend the owner account.");
	const expiry = until ? new Date(until) : null;
	if (expiry && isNaN(expiry.getTime())) throw new HttpsError("invalid-argument", "invalid until date");
	const ref = db.collection("account_restrictions").doc();
	const batch = db.batch();
	batch.set(ref, { uid, type: "suspension", reason, createdAt: nowTs(), createdBy: request.auth.uid, expiresAt: expiry, active: true });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "suspend_account", targetId: uid, at: nowTs(), details: { reason, until: until || null } });
	await batch.commit();
	return { restrictionId: ref.id, uid, type: "suspension" };
});

exports.adminBanAccount = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, reason } = request.data || {};
	if (!uid || typeof uid !== "string") throw new HttpsError("invalid-argument", "uid required");
	if (!reason || typeof reason !== "string") throw new HttpsError("invalid-argument", "reason required");
	if (uid === (process.env.L_NEXUS_OWNER_UID || "").trim()) throw new HttpsError("permission-denied", "Cannot ban the owner account.");
	const ref = db.collection("account_restrictions").doc();
	const batch = db.batch();
	batch.set(ref, { uid, type: "ban", reason, createdAt: nowTs(), createdBy: request.auth.uid, expiresAt: null, active: true });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "ban_account", targetId: uid, at: nowTs(), details: { reason } });
	await batch.commit();
	return { restrictionId: ref.id, uid, type: "ban" };
});

exports.adminRestoreAccount = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { restrictionId } = request.data || {};
	if (!restrictionId || typeof restrictionId !== "string") throw new HttpsError("invalid-argument", "restrictionId required");
	const ref = db.collection("account_restrictions").doc(restrictionId);
	const snap = await ref.get();
	if (!snap.exists) throw new HttpsError("not-found", "Restriction not found.");
	const batch = db.batch();
	batch.update(ref, { active: false, restoredAt: nowTs(), restoredBy: request.auth.uid });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "restore_account", targetId: snap.data().uid, at: nowTs(), details: { restrictionId } });
	await batch.commit();
	return { restrictionId, restored: true };
});

exports.adminListAuditLog = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { limit: rawLimit, cursor } = request.data || {};
	const limit = Math.min(Math.max(Number(rawLimit) || 50, 1), 200);
	let q = db.collection("admin_audit_log").orderBy("at", "desc").limit(limit);
	if (cursor && typeof cursor === "string") {
		const cursorDoc = await db.collection("admin_audit_log").doc(cursor).get();
		if (cursorDoc.exists) q = q.startAfter(cursorDoc);
	}
	const snap = await q.get();
	const entries = snap.docs.map((d) => ({ id: d.id, ...d.data() }));
	const nextCursor = snap.docs.length === limit ? snap.docs[snap.docs.length - 1].id : null;
	return { entries, nextCursor, hasMore: nextCursor !== null };
});


// ---- Account restriction enforcement (Module 3 Phase 2) ----

const { isExpiredSuspension, isActiveRestriction } = require("./account_restriction_logic");

async function getActiveRestriction(uid) {
	if (!uid) return null;
	const snap = await db.collection("account_restrictions").where("uid", "==", uid).where("active", "==", true).orderBy("createdAt", "desc").limit(1).get();
	if (snap.empty) return null;
	const doc = snap.docs[0];
	const data = doc.data();
	const restriction = { id: doc.id, ...data, expiresAt: data.expiresAt ? (data.expiresAt.toDate ? data.expiresAt.toDate() : new Date(data.expiresAt)) : null };
	if (isActiveRestriction(restriction, new Date()) === false && isExpiredSuspension(restriction, new Date())) {
		await doc.ref.update({ active: false, expiredAt: nowTs() });
		return null;
	}
	if (!isActiveRestriction(restriction, new Date())) return null;
	return { id: doc.id, ...data };
}

async function requireNotRestricted(uid) {
	const restriction = await getActiveRestriction(uid);
	if (restriction) {
		throw new HttpsError("permission-denied", "Account is restricted: " + (restriction.type || "suspended"));
	}
}

exports.checkAccountRestriction = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const restriction = await getActiveRestriction(request.auth.uid);
	return { restricted: !!restriction, restriction: restriction || null };
});

exports.adminListAccountRestrictions = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, limit: rawLimit, cursor } = request.data || {};
	const limit = Math.min(Math.max(Number(rawLimit) || 50, 1), 200);
	let q;
	if (uid && typeof uid === "string") {
		q = db.collection("account_restrictions").where("uid", "==", uid).orderBy("createdAt", "desc").limit(limit);
	} else {
		q = db.collection("account_restrictions").orderBy("createdAt", "desc").limit(limit);
	}
	if (cursor && typeof cursor === "string") {
		const cursorDoc = await db.collection("account_restrictions").doc(cursor).get();
		if (cursorDoc.exists) q = q.startAfter(cursorDoc);
	}
	const snap = await q.get();
	const restrictions = snap.docs.map((d) => ({ id: d.id, ...d.data() }));
	const nextCursor = snap.docs.length === limit ? snap.docs[snap.docs.length - 1].id : null;
	return { restrictions, nextCursor, hasMore: nextCursor !== null };
});


const { NOTIFICATION_TYPES, sendNotification, listNotifications, markRead } = require("./notifications");

exports.listMyNotifications = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	await requireNotRestricted(uid);
	const items = await listNotifications(db, uid, 50);
	return { notifications: items };
});

exports.markNotificationRead = onCall({ cors: true }, async (request) => {
	if (!request.auth || !request.auth.uid) throw new HttpsError("unauthenticated", "Sign in required.");
	const uid = request.auth.uid;
	const { notificationId } = request.data || {};
	if (!notificationId || typeof notificationId !== "string") throw new HttpsError("invalid-argument", "notificationId required");
	try {
		await markRead(db, uid, notificationId);
	} catch (e) {
		throw new HttpsError("permission-denied", e.message);
	}
	return { ok: true };
});

exports.adminSendNotification = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { recipientUid, type, title, body, metadata, idempotencyKey } = request.data || {};
	if (!recipientUid || typeof recipientUid !== "string") throw new HttpsError("invalid-argument", "recipientUid required");
	const key = idempotencyKey || ("admin-" + request.auth.uid + "-" + Date.now());
	const result = await sendNotification(db, { recipientUid, type, title, body, metadata, idempotencyKey: key, actorUid: request.auth.uid });
	await db.collection("admin_audit_log").add({ actorUid: request.auth.uid, action: "send_notification", targetId: recipientUid, at: nowTs(), details: { type, notificationId: result.notificationId, created: result.created } });
	return result;
});


// ---- Support ticket administration (Module 3) ----

exports.adminListSupportTickets = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { status, limit: rawLimit } = request.data || {};
	const limit = Math.min(Math.max(Number(rawLimit) || 50, 1), 200);
	let q = db.collectionGroup("tickets").orderBy("createdAt", "desc").limit(limit);
	if (status && typeof status === "string") {
		q = db.collectionGroup("tickets").where("status", "==", status).orderBy("createdAt", "desc").limit(limit);
	}
	const snap = await q.get();
	return { tickets: snap.docs.map((d) => ({ id: d.id, path: d.ref.path, ...d.data() })) };
});

exports.adminGetSupportTicket = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, ticketId } = request.data || {};
	if (!uid || !ticketId || typeof uid !== "string" || typeof ticketId !== "string") throw new HttpsError("invalid-argument", "uid and ticketId required");
	const ticketRef = db.collection("support_requests").doc(uid).collection("tickets").doc(ticketId);
	const snap = await ticketRef.get();
	if (!snap.exists) throw new HttpsError("not-found", "Ticket not found.");
	const replies = await ticketRef.collection("replies").orderBy("createdAt", "asc").get();
	return { ticket: { id: snap.id, ...snap.data() }, replies: replies.docs.map((d) => ({ id: d.id, ...d.data() })) };
});

exports.adminReplySupportTicket = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, ticketId, message } = request.data || {};
	if (!uid || !ticketId || typeof uid !== "string" || typeof ticketId !== "string") throw new HttpsError("invalid-argument", "uid and ticketId required");
	if (!message || typeof message !== "string" || message.trim().length === 0) throw new HttpsError("invalid-argument", "message required");
	const ticketRef = db.collection("support_requests").doc(uid).collection("tickets").doc(ticketId);
	const snap = await ticketRef.get();
	if (!snap.exists) throw new HttpsError("not-found", "Ticket not found.");
	const replyRef = ticketRef.collection("replies").doc();
	const batch = db.batch();
	batch.set(replyRef, { senderUid: request.auth.uid, senderRole: "admin", message: message.trim(), createdAt: nowTs() });
	batch.update(ticketRef, { status: "awaiting_user", updatedAt: nowTs() });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "reply_support_ticket", targetId: ticketId, at: nowTs(), details: { uid } });
	await batch.commit();
	// Notify the customer.
	await sendNotification(db, { recipientUid: uid, type: "ticket_reply", title: "Support reply", body: message.trim().slice(0, 200), metadata: { ticketId }, idempotencyKey: "ticket-reply-" + replyRef.id, actorUid: request.auth.uid });
	return { replyId: replyRef.id, ticketId };
});

exports.adminUpdateSupportTicketStatus = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, ticketId, status } = request.data || {};
	if (!uid || !ticketId || typeof uid !== "string" || typeof ticketId !== "string") throw new HttpsError("invalid-argument", "uid and ticketId required");
	const valid = ["pending", "open", "under_review", "awaiting_user", "resolved", "closed"];
	if (!valid.includes(status)) throw new HttpsError("invalid-argument", "invalid status");
	const ticketRef = db.collection("support_requests").doc(uid).collection("tickets").doc(ticketId);
	const snap = await ticketRef.get();
	if (!snap.exists) throw new HttpsError("not-found", "Ticket not found.");
	const batch = db.batch();
	batch.update(ticketRef, { status, updatedAt: nowTs() });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "update_support_ticket_status", targetId: ticketId, at: nowTs(), details: { uid, status } });
	await batch.commit();
	return { ticketId, status };
});

exports.adminUpdateSupportTicketPriority = onCall({ cors: true }, async (request) => {
	requireOwner(request);
	const { uid, ticketId, priority } = request.data || {};
	if (!uid || !ticketId || typeof uid !== "string" || typeof ticketId !== "string") throw new HttpsError("invalid-argument", "uid and ticketId required");
	const valid = ["low", "normal", "high", "urgent"];
	if (!valid.includes(priority)) throw new HttpsError("invalid-argument", "invalid priority");
	const ticketRef = db.collection("support_requests").doc(uid).collection("tickets").doc(ticketId);
	const snap = await ticketRef.get();
	if (!snap.exists) throw new HttpsError("not-found", "Ticket not found.");
	const batch = db.batch();
	batch.update(ticketRef, { priority, updatedAt: nowTs() });
	batch.set(db.collection("admin_audit_log").doc(), { actorUid: request.auth.uid, action: "update_support_ticket_priority", targetId: ticketId, at: nowTs(), details: { uid, priority } });
	await batch.commit();
	return { ticketId, priority };
});

