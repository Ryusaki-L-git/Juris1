"use strict";

// Quotation state machine and validation helpers for LED Module 2B.
// All commercial terms are admin-determined. Customers cannot set prices.

const QUOTE_STATES = Object.freeze([
	"requested",
	"under_review",
	"draft",
	"approved",
	"sent",
	"accepted",
	"rejected",
	"expired",
	"cancelled",
]);

// Allowed transitions: from -> Set of allowed next states.
const TRANSITIONS = Object.freeze({
	requested: new Set(["under_review", "rejected", "cancelled", "expired"]),
	under_review: new Set(["draft", "rejected", "cancelled", "expired"]),
	draft: new Set(["approved", "rejected", "cancelled", "expired"]),
	approved: new Set(["sent", "rejected", "cancelled", "expired"]),
	sent: new Set(["accepted", "rejected", "cancelled", "expired"]),
	accepted: new Set([]),
	rejected: new Set([]),
	expired: new Set([]),
	cancelled: new Set([]),
});

function isValidState(s) {
	return QUOTE_STATES.indexOf(s) !== -1;
}

function canTransition(from, to) {
	if (!isValidState(from) || !isValidState(to)) return false;
	const set = TRANSITIONS[from];
	return !!set && set.has(to);
}

function validateIndividualRequest(data) {
	const errors = [];
	if (!data || typeof data !== "object") return { ok: false, errors: ["invalid_payload"] };
	const storage = Number(data.storageGb);
	const tokens = Number(data.caseTokens);
	const credits = Number(data.jurisCredits);
	if (!Number.isFinite(storage) || storage < 0 || storage > 100000) errors.push("storage_invalid");
	if (!Number.isFinite(tokens) || tokens < 0 || tokens > 1000000) errors.push("case_tokens_invalid");
	if (!Number.isFinite(credits) || credits < 0 || credits > 1000000) errors.push("juris_credits_invalid");
	const duration = data.durationMonths;
	if (duration != null && (typeof duration !== "number" || duration < 1 || duration > 12)) errors.push("duration_invalid");
	if (data.additionalRequirements != null && typeof data.additionalRequirements !== "string") errors.push("requirements_invalid");
	if (data.additionalRequirements && String(data.additionalRequirements).length > 4000) errors.push("requirements_too_long");
	return { ok: errors.length === 0, errors };
}

function validateChamberRequest(data) {
	const errors = [];
	if (!data || typeof data !== "object") return { ok: false, errors: ["invalid_payload"] };
	const members = Number(data.members);
	const storage = Number(data.sharedStorageGb);
	const tokens = Number(data.sharedCaseTokens);
	const credits = Number(data.sharedJurisCredits);
	if (!Number.isFinite(members) || members < 1 || members > 500) errors.push("members_invalid");
	if (!Number.isFinite(storage) || storage < 0 || storage > 100000) errors.push("storage_invalid");
	if (!Number.isFinite(tokens) || tokens < 0 || tokens > 1000000) errors.push("case_tokens_invalid");
	if (!Number.isFinite(credits) || credits < 0 || credits > 1000000) errors.push("juris_credits_invalid");
	if (data.chamberName != null && typeof data.chamberName !== "string") errors.push("chamber_name_invalid");
	if (data.chamberName && String(data.chamberName).length > 200) errors.push("chamber_name_too_long");
	if (data.memberAllocations != null && typeof data.memberAllocations !== "object") errors.push("allocations_invalid");
	// Member allocations must not exceed pool.
	if (data.memberAllocations && typeof data.memberAllocations === "object") {
		let usedTokens = 0, usedCredits = 0, usedStorage = 0;
		for (const k of Object.keys(data.memberAllocations)) {
			const a = data.memberAllocations[k] || {};
			usedTokens += Number(a.caseTokens) || 0;
			usedCredits += Number(a.jurisCredits) || 0;
			usedStorage += Number(a.storageGb) || 0;
		}
		if (usedTokens > tokens) errors.push("member_tokens_exceed_pool");
		if (usedCredits > credits) errors.push("member_credits_exceed_pool");
		if (usedStorage > storage) errors.push("member_storage_exceeds_pool");
	}
	if (data.additionalRequirements != null && typeof data.additionalRequirements !== "string") errors.push("requirements_invalid");
	if (data.additionalRequirements && String(data.additionalRequirements).length > 4000) errors.push("requirements_too_long");
	return { ok: errors.length === 0, errors };
}

function validateEnterpriseEnquiry(data) {
	const errors = [];
	if (!data || typeof data !== "object") return { ok: false, errors: ["invalid_payload"] };
	if (!data.firmName || typeof data.firmName !== "string" || data.firmName.trim().length === 0) errors.push("firm_name_required");
	if (data.firmName && String(data.firmName).length > 200) errors.push("firm_name_too_long");
	const members = Number(data.memberCount);
	if (!Number.isFinite(members) || members < 1 || members > 10000) errors.push("member_count_invalid");
	const storage = Number(data.storageGb);
	if (!Number.isFinite(storage) || storage < 0 || storage > 100000) errors.push("storage_invalid");
	const tokens = Number(data.caseTokens);
	if (!Number.isFinite(tokens) || tokens < 0 || tokens > 1000000) errors.push("case_tokens_invalid");
	const credits = Number(data.jurisCredits);
	if (!Number.isFinite(credits) || credits < 0 || credits > 1000000) errors.push("juris_credits_invalid");
	if (data.contactInfo != null && typeof data.contactInfo !== "string") errors.push("contact_invalid");
	if (data.contactInfo && String(data.contactInfo).length > 500) errors.push("contact_too_long");
	if (data.additionalRequirements != null && typeof data.additionalRequirements !== "string") errors.push("requirements_invalid");
	if (data.additionalRequirements && String(data.additionalRequirements).length > 4000) errors.push("requirements_too_long");
	return { ok: errors.length === 0, errors };
}

const ENQUIRY_STATES = Object.freeze(["submitted", "under_review", "quoted", "closed"]);
const ENQUIRY_TRANSITIONS = Object.freeze({
	submitted: new Set(["under_review", "quoted", "closed"]),
	under_review: new Set(["quoted", "closed"]),
	quoted: new Set(["closed"]),
	closed: new Set([]),
});

function isValidEnquiryState(s) {
	return ENQUIRY_STATES.indexOf(s) !== -1;
}

function canTransitionEnquiry(from, to) {
	if (!isValidEnquiryState(from) || !isValidEnquiryState(to)) return false;
	const set = ENQUIRY_TRANSITIONS[from];
	return !!set && set.has(to);
}

module.exports = {
  QUOTE_STATES,
  TRANSITIONS,
  isValidState,
  canTransition,
  validateIndividualRequest,
  validateChamberRequest,
  validateEnterpriseEnquiry,
  ENQUIRY_STATES,
  ENQUIRY_TRANSITIONS,
  isValidEnquiryState,
  canTransitionEnquiry,
};
