"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {
	canTransition,
	isValidState,
	validateIndividualRequest,
	validateChamberRequest,
	validateEnterpriseEnquiry,
} = require("../quotations");

test("state machine allows valid transitions", () => {
	assert.equal(canTransition("requested", "under_review"), true);
	assert.equal(canTransition("under_review", "draft"), true);
	assert.equal(canTransition("draft", "approved"), true);
	assert.equal(canTransition("approved", "sent"), true);
	assert.equal(canTransition("sent", "accepted"), true);
});

test("state machine blocks invalid transitions", () => {
	assert.equal(canTransition("accepted", "sent"), false);
	assert.equal(canTransition("cancelled", "requested"), false);
	assert.equal(canTransition("rejected", "approved"), false);
	assert.equal(canTransition("sent", "draft"), false);
});

test("state machine rejects unknown states", () => {
	assert.equal(canTransition("foo", "sent"), false);
	assert.equal(canTransition("requested", "bar"), false);
	assert.equal(isValidState("requested"), true);
	assert.equal(isValidState("nope"), false);
});

test("validateIndividualRequest accepts valid", () => {
	const r = validateIndividualRequest({ storageGb: 10, caseTokens: 100, jurisCredits: 50 });
	assert.equal(r.ok, true);
});

test("validateIndividualRequest rejects invalid", () => {
	const r = validateIndividualRequest({ storageGb: -1, caseTokens: 100, jurisCredits: 50 });
	assert.equal(r.ok, false);
	assert.ok(r.errors.includes("storage_invalid"));
});

test("validateChamberRequest rejects over-allocation", () => {
	const r = validateChamberRequest({
		members: 3, sharedStorageGb: 10, sharedCaseTokens: 100, sharedJurisCredits: 50,
		memberAllocations: { u1: { caseTokens: 60, jurisCredits: 30, storageGb: 6 }, u2: { caseTokens: 60, jurisCredits: 30, storageGb: 6 } },
	});
	assert.equal(r.ok, false);
	assert.ok(r.errors.includes("member_tokens_exceed_pool"));
});

test("validateChamberRequest accepts valid", () => {
	const r = validateChamberRequest({ members: 3, sharedStorageGb: 10, sharedCaseTokens: 100, sharedJurisCredits: 50 });
	assert.equal(r.ok, true);
});

test("validateEnterpriseEnquiry requires firm name", () => {
	const r = validateEnterpriseEnquiry({ memberCount: 5, storageGb: 10, caseTokens: 100, jurisCredits: 50 });
	assert.equal(r.ok, false);
	assert.ok(r.errors.includes("firm_name_required"));
});

test("enquiry state machine allows valid transitions", () => {
	const { canTransitionEnquiry } = require("../quotations");
	assert.equal(canTransitionEnquiry("submitted", "under_review"), true);
	assert.equal(canTransitionEnquiry("under_review", "quoted"), true);
	assert.equal(canTransitionEnquiry("quoted", "closed"), true);
});

test("enquiry state machine blocks invalid transitions", () => {
	const { canTransitionEnquiry } = require("../quotations");
	assert.equal(canTransitionEnquiry("closed", "submitted"), false);
	assert.equal(canTransitionEnquiry("quoted", "under_review"), false);
});