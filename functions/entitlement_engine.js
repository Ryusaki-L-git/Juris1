"use strict";

const { findPlan } = require("./subscription_catalogue");

// Resolve entitlements from a subscription document. Returns null when no
// active/known subscription is present (free tier).
function resolveEntitlements(subscription) {
	if (!subscription || typeof subscription !== "object") return null;
	const planId = subscription.planId;
	const audience = subscription.audience === "team" ? "team" : "individual";
	const plan = findPlan(planId, audience);
	if (!plan) return null;
	const status = subscription.status;
	if (status && status !== "active" && status !== "past_due") {
		// Only active (or past_due within grace) subscriptions grant entitlements.
		if (status !== "past_due") return null;
	}
	return {
		planId: plan.id,
		planVersion: subscription.planVersion || null,
		audience,
		status: status || "active",
		storageBytes: plan.storageBytes,
		caseTokens: plan.caseTokens,
		jurisCredits: plan.jurisCredits,
		members: plan.members,
		custom: !!plan.custom,
	};
}

function hasStorageQuota(entitlements, usedBytes) {
	if (!entitlements || entitlements.storageBytes == null) return false;
	if (entitlements.storageBytes === 0) return usedBytes === 0; // free tier: no cloud storage
	return usedBytes <= entitlements.storageBytes;
}

function hasCaseTokens(entitlements, required) {
	if (!entitlements || entitlements.caseTokens == null) return required === 0;
	return entitlements.caseTokens >= required;
}

function hasJurisCredits(entitlements, required) {
	if (!entitlements || entitlements.jurisCredits == null) return required === 0;
	return entitlements.jurisCredits >= required;
}

function validateTeamPool(pool, allocations) {
	// allocations: { memberUid: { caseTokens, jurisCredits, storageBytes } }
	if (!pool || typeof pool !== "object") {
		return { ok: false, reason: "pool_missing" };
	}
	const poolTokens = Number(pool.caseTokens) || 0;
	const poolCredits = Number(pool.jurisCredits) || 0;
	const poolStorage = Number(pool.storageBytes) || 0;
	let usedTokens = 0;
	let usedCredits = 0;
	let usedStorage = 0;
	for (const uid of Object.keys(allocations || {})) {
		const a = allocations[uid] || {};
		usedTokens += Number(a.caseTokens) || 0;
		usedCredits += Number(a.jurisCredits) || 0;
		usedStorage += Number(a.storageBytes) || 0;
	}
	if (usedTokens > poolTokens) return { ok: false, reason: "case_tokens_exceed_pool" };
	if (usedCredits > poolCredits) return { ok: false, reason: "juris_credits_exceed_pool" };
	if (usedStorage > poolStorage) return { ok: false, reason: "storage_exceeds_pool" };
	return { ok: true, used: { caseTokens: usedTokens, jurisCredits: usedCredits, storageBytes: usedStorage } };
}

module.exports = {
	resolveEntitlements,
	hasStorageQuota,
	hasCaseTokens,
	hasJurisCredits,
	validateTeamPool,
};
