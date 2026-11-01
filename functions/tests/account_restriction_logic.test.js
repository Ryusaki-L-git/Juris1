"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { isExpiredSuspension, isPermanentBan, isActiveRestriction, canExpire } = require("../account_restriction_logic");

const now = new Date("2026-11-01T10:00:00Z");

test("expired suspension is detected", () => {
	const r = { type: "suspension", active: true, expiresAt: new Date("2026-10-01T00:00:00Z") };
	assert.equal(isExpiredSuspension(r, now), true);
	assert.equal(isActiveRestriction(r, now), false);
});

test("active suspension is not expired", () => {
	const r = { type: "suspension", active: true, expiresAt: new Date("2026-12-01T00:00:00Z") };
	assert.equal(isExpiredSuspension(r, now), false);
	assert.equal(isActiveRestriction(r, now), true);
});

test("permanent ban never expires", () => {
	const r = { type: "ban", active: true, expiresAt: null };
	assert.equal(isPermanentBan(r), true);
	assert.equal(isExpiredSuspension(r, now), false);
	assert.equal(isActiveRestriction(r, now), true);
	assert.equal(canExpire(r), false);
});

test("inactive restriction is not active", () => {
	const r = { type: "suspension", active: false, expiresAt: new Date("2026-12-01T00:00:00Z") };
	assert.equal(isActiveRestriction(r, now), false);
});

test("null restriction is not active", () => {
	assert.equal(isActiveRestriction(null, now), false);
	assert.equal(isExpiredSuspension(null, now), false);
});

test("suspension without expiry does not expire", () => {
	const r = { type: "suspension", active: true, expiresAt: null };
	assert.equal(isExpiredSuspension(r, now), false);
	assert.equal(canExpire(r), false);
});

test("canExpire true for suspension with expiry", () => {
	const r = { type: "suspension", active: true, expiresAt: new Date("2026-12-01T00:00:00Z") };
	assert.equal(canExpire(r), true);
});
