"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {
	resolveEntitlements,
	hasStorageQuota,
	hasCaseTokens,
	hasJurisCredits,
	validateTeamPool,
} = require("../entitlement_engine");

const STARTER_SUB = { planId: "starter", audience: "individual", status: "active", planVersion: "v2-2026-10" };

test("resolveEntitlements returns starter entitlements", () => {
	const e = resolveEntitlements(STARTER_SUB);
	assert.equal(e.planId, "starter");
	assert.equal(e.storageBytes, 10 * 1024 * 1024 * 1024);
	assert.equal(e.caseTokens, 100);
	assert.equal(e.jurisCredits, 50);
	assert.equal(e.members, 1);
});

test("resolveEntitlements returns null for unknown plan", () => {
	assert.equal(resolveEntitlements({ planId: "nope", audience: "individual", status: "active" }), null);
});

test("resolveEntitlements returns null for cancelled", () => {
	assert.equal(resolveEntitlements({ planId: "starter", audience: "individual", status: "cancelled" }), null);
});

test("resolveEntitlements returns null for null", () => {
	assert.equal(resolveEntitlements(null), null);
});

test("hasStorageQuota enforces limit", () => {
	const e = resolveEntitlements(STARTER_SUB);
	assert.equal(hasStorageQuota(e, 5 * 1024 * 1024 * 1024), true);
	assert.equal(hasStorageQuota(e, 20 * 1024 * 1024 * 1024), false);
});

test("hasCaseTokens enforces balance", () => {
	const e = resolveEntitlements(STARTER_SUB);
	assert.equal(hasCaseTokens(e, 50), true);
	assert.equal(hasCaseTokens(e, 200), false);
});

test("hasJurisCredits enforces balance", () => {
	const e = resolveEntitlements(STARTER_SUB);
	assert.equal(hasJurisCredits(e, 25), true);
	assert.equal(hasJurisCredits(e, 100), false);
});

test("validateTeamPool rejects over-allocation", () => {
	const pool = { caseTokens: 300, jurisCredits: 100, storageBytes: 30 * 1024 * 1024 * 1024 };
	const ok = validateTeamPool(pool, {
		"u1": { caseTokens: 200, jurisCredits: 50, storageBytes: 10 * 1024 * 1024 * 1024 },
	});
	assert.equal(ok.ok, true);
	const bad = validateTeamPool(pool, {
		"u1": { caseTokens: 200, jurisCredits: 50, storageBytes: 10 * 1024 * 1024 * 1024 },
		"u2": { caseTokens: 200, jurisCredits: 50, storageBytes: 10 * 1024 * 1024 * 1024 },
	});
	assert.equal(bad.ok, false);
	assert.equal(bad.reason, "case_tokens_exceed_pool");
});

test("validateTeamPool handles missing pool", () => {
	assert.equal(validateTeamPool(null, {}).ok, false);
});