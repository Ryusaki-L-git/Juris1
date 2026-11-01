"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { CURRENCIES, validateCurrency, creditPurchasedBalance, getPurchasedBalance } = require("../purchased_balance_ledger");

function makeMockDb() {
	const store = {};
	const ledger = {};
	return {
		collection(name) {
			if (name === "purchased_balances") {
				return {
					doc(id) {
						return {
							async get() { return store[id] ? { exists: true, data: () => store[id] } : { exists: false }; },
							async set(data, opts) { store[id] = { ...store[id], ...data }; },
						};
					},
				};
			}
			if (name === "balance_ledger") {
				return {
					doc(id) {
						return {
							async get() { return ledger[id] ? { exists: true, data: () => ledger[id] } : { exists: false }; },
							async set(data) { ledger[id] = data; },
						};
					},
				};
			}
			return { doc: () => ({ async get() { return { exists: false }; }, async set() {} }) };
		},
		async runTransaction(fn) {
			const txn = {
				async get(ref) { return ref.get ? await ref.get() : { exists: false }; },
				set(ref, data, opts) { ref.set(data, opts); },
			};
			await fn(txn);
		},
		_store: store,
		_ledger: ledger,
	};
}

test("validateCurrency accepts valid currencies", () => {
	assert.equal(validateCurrency("case_tokens"), true);
	assert.equal(validateCurrency("juris_credits"), true);
	assert.equal(validateCurrency("foo"), false);
});

test("creditPurchasedBalance credits once", async () => {
	const db = makeMockDb();
	const r1 = await creditPurchasedBalance(db, { uid: "u1", currency: "case_tokens", amount: 100, reference: "pay-1", actorUid: "admin", idempotencyKey: "k1" });
	assert.equal(r1.credited, true);
	assert.equal(r1.balance, 100);
	const r2 = await creditPurchasedBalance(db, { uid: "u1", currency: "case_tokens", amount: 100, reference: "pay-1", actorUid: "admin", idempotencyKey: "k1" });
	assert.equal(r2.credited, false);
	assert.equal(r2.idempotent, true);
	assert.equal(r2.balance, 100);
});

test("creditPurchasedBalance rejects invalid amount", async () => {
	const db = makeMockDb();
	await assert.rejects(() => creditPurchasedBalance(db, { uid: "u1", currency: "case_tokens", amount: -5, reference: "x", idempotencyKey: "k2" }));
});

test("getPurchasedBalance returns 0 for missing", async () => {
	const db = makeMockDb();
	assert.equal(await getPurchasedBalance(db, "u1", "case_tokens"), 0);
});

test("getPurchasedBalance returns credited amount", async () => {
	const db = makeMockDb();
	await creditPurchasedBalance(db, { uid: "u1", currency: "juris_credits", amount: 50, reference: "p2", actorUid: "admin", idempotencyKey: "k3" });
	assert.equal(await getPurchasedBalance(db, "u1", "juris_credits"), 50);
});
