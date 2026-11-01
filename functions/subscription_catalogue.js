"use strict";

// Approved LED Subscription Catalogue V2.
// All prices are integer paise (INR * 100). Do not use floating point for
// money. Annual billing and unused-allowance policies are intentionally
// unresolved and are NOT represented here.

const GB = 1024 * 1024 * 1024;

const INDIVIDUAL_PLANS = Object.freeze([
	{ id: "free", name: "Free", monthlyPricePaise: 0, annualPricePaise: 0, storageBytes: 0, caseTokens: 0, jurisCredits: 0, members: 1, custom: false },
	{ id: "starter", name: "Starter", monthlyPricePaise: 29900, annualPricePaise: 29900*12 - 10000, storageBytes: 10 * GB, caseTokens: 100, jurisCredits: 50, members: 1, custom: false },
	{ id: "professional", name: "Professional", monthlyPricePaise: 59900, annualPricePaise: 59900*12 - 10000, storageBytes: 20 * GB, caseTokens: 250, jurisCredits: 100, members: 1, custom: false },
	{ id: "advocate_pro", name: "Advocate Pro", monthlyPricePaise: 99900, annualPricePaise: 99900*12 - 10000, storageBytes: 50 * GB, caseTokens: 500, jurisCredits: 200, members: 1, custom: false },
	{ id: "legend", name: "LEGEND", monthlyPricePaise: 149900, annualPricePaise: 149900*12 - 10000, storageBytes: 100 * GB, caseTokens: 800, jurisCredits: 350, members: 1, custom: false },
	{ id: "custom_individual", name: "Custom Individual", monthlyPricePaise: null, annualPricePaise: null, storageBytes: null, caseTokens: null, jurisCredits: null, members: 1, custom: true },
]);

const TEAM_PLANS = Object.freeze([
	{ id: "chamber_mini", name: "Chamber Mini", monthlyPricePaise: 99900, annualPricePaise: 99900*12 - 10000, members: 3, storageBytes: 30 * GB, caseTokens: 300, jurisCredits: 100, custom: false },
	{ id: "chamber_plus", name: "Chamber Plus", monthlyPricePaise: 199900, annualPricePaise: 199900*12 - 10000, members: 5, storageBytes: 60 * GB, caseTokens: 750, jurisCredits: 250, custom: false },
	{ id: "chamber_growth", name: "Chamber Growth", monthlyPricePaise: 399900, annualPricePaise: 399900*12 - 10000, members: 10, storageBytes: 150 * GB, caseTokens: 1500, jurisCredits: 500, custom: false },
	{ id: "chamber_max", name: "Chamber Max", monthlyPricePaise: 799900, annualPricePaise: 799900*12 - 10000, members: 25, storageBytes: 500 * GB, caseTokens: 3500, jurisCredits: 1000, custom: false },
	{ id: "chamber_legion", name: "Chamber LEGION", monthlyPricePaise: 1599900, annualPricePaise: 1599900*12 - 10000, members: 50, storageBytes: 1024 * GB, caseTokens: 7500, jurisCredits: 2000, custom: false },
	{ id: "custom_chamber", name: "Custom Chamber", monthlyPricePaise: null, annualPricePaise: null, members: null, storageBytes: null, caseTokens: null, jurisCredits: null, custom: true },
]);

const CATALOGUE_VERSION = "v2-2026-10";

function findPlan(planId, audience) {
	const list = audience === "team" ? TEAM_PLANS : INDIVIDUAL_PLANS;
	return list.find((p) => p.id === planId) || null;
}

function validatePlanId(planId, audience) {
	if (typeof planId !== "string" || planId.trim().length === 0) {
		return { ok: false, reason: "plan_id_required" };
	}
	const plan = findPlan(planId.trim(), audience);
	if (!plan) {
		return { ok: false, reason: "unknown_plan" };
	}
	if (plan.custom) {
		return { ok: true, plan, custom: true };
	}
	return { ok: true, plan, custom: false };
}

function catalogue() {
	return {
		version: CATALOGUE_VERSION,
		individual: INDIVIDUAL_PLANS,
		team: TEAM_PLANS,
		annualBillingEnabled: true,
	cloudStorageCancellationNoticeDays: 10,
	failedRenewalGraceDays: 7,
	downgradeEffective: "next_billing_cycle",
	upgradeEffective: "immediate",
		allowanceRolloverPolicy: "indefinite",
		purchasedTokenTreatment: "never_expire",
		jurisCreditExpiryPolicy: "never_expire",
	};
}

module.exports = {
	INDIVIDUAL_PLANS,
	TEAM_PLANS,
	CATALOGUE_VERSION,
	findPlan,
	validatePlanId,
	catalogue,
};
