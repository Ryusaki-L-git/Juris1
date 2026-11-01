"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {
	INDIVIDUAL_PLANS,
	TEAM_PLANS,
	CATALOGUE_VERSION,
	validatePlanId,
	catalogue,
} = require("../subscription_catalogue");

test("individual catalogue has exact approved V2 values", () => {
	const byId = (id) => INDIVIDUAL_PLANS.find((p) => p.id === id);
	assert.equal(byId("free").monthlyPricePaise, 0);
	assert.equal(byId("starter").monthlyPricePaise, 29900);
	assert.equal(byId("starter").storageBytes, 10 * 1024 * 1024 * 1024);
	assert.equal(byId("starter").caseTokens, 100);
	assert.equal(byId("starter").jurisCredits, 50);
	assert.equal(byId("professional").monthlyPricePaise, 59900);
	assert.equal(byId("professional").storageBytes, 20 * 1024 * 1024 * 1024);
	assert.equal(byId("professional").caseTokens, 250);
	assert.equal(byId("professional").jurisCredits, 100);
	assert.equal(byId("advocate_pro").monthlyPricePaise, 99900);
	assert.equal(byId("advocate_pro").storageBytes, 50 * 1024 * 1024 * 1024);
	assert.equal(byId("advocate_pro").caseTokens, 500);
	assert.equal(byId("advocate_pro").jurisCredits, 200);
	assert.equal(byId("legend").monthlyPricePaise, 149900);
	assert.equal(byId("legend").storageBytes, 100 * 1024 * 1024 * 1024);
	assert.equal(byId("legend").caseTokens, 800);
	assert.equal(byId("legend").jurisCredits, 350);
});

test("team catalogue has exact approved V2 values", () => {
	const byId = (id) => TEAM_PLANS.find((p) => p.id === id);
	assert.equal(byId("chamber_mini").monthlyPricePaise, 99900);
	assert.equal(byId("chamber_mini").members, 3);
	assert.equal(byId("chamber_mini").storageBytes, 30 * 1024 * 1024 * 1024);
	assert.equal(byId("chamber_mini").caseTokens, 300);
	assert.equal(byId("chamber_mini").jurisCredits, 100);
	assert.equal(byId("chamber_legion").monthlyPricePaise, 1599900);
	assert.equal(byId("chamber_legion").members, 50);
	assert.equal(byId("chamber_legion").storageBytes, 1024 * 1024 * 1024 * 1024);
	assert.equal(byId("chamber_legion").caseTokens, 7500);
	assert.equal(byId("chamber_legion").jurisCredits, 2000);
});

test("validatePlanId rejects unknown plans", () => {
	assert.equal(validatePlanId("nope", "individual").ok, false);
	assert.equal(validatePlanId("", "individual").ok, false);
	assert.equal(validatePlanId(null, "team").ok, false);
});

test("validatePlanId accepts known plans", () => {
	assert.equal(validatePlanId("starter", "individual").ok, true);
	assert.equal(validatePlanId("chamber_mini", "team").ok, true);
	assert.equal(validatePlanId("custom_individual", "individual").custom, true);
});

test("catalogue version and policy flags", () => {
	const c = catalogue();
	assert.equal(c.version, "v2-2026-10");
	assert.equal(c.annualBillingEnabled, true);
	assert.equal(c.allowanceRolloverPolicy, "indefinite");
	assert.equal(c.purchasedTokenTreatment, "never_expire");
	assert.equal(c.jurisCreditExpiryPolicy, "never_expire");
	assert.equal(c.cloudStorageCancellationNoticeDays, 10);
	assert.equal(c.failedRenewalGraceDays, 7);
});