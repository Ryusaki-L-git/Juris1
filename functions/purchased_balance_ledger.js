"use strict";

// Purchased balance ledger foundation for LED Module 2.
// Purchased Case Tokens and JURIS Credits are tracked separately from
// monthly plan-included allowances. All writes are server-authoritative.
// Only a future verified server-side payment event may call creditPurchasedBalance.

const CURRENCIES = Object.freeze(["case_tokens", "juris_credits"]);

function validateCurrency(currency) {
	return typeof currency === "string" && CURRENCIES.indexOf(currency) !== -1;
}

async function creditPurchasedBalance(db, { uid, currency, amount, reference, actorUid, idempotencyKey }) {
	if (!uid || typeof uid !== "string") throw new Error("uid required");
	if (!validateCurrency(currency)) throw new Error("invalid currency");
	if (typeof amount !== "number" || !Number.isInteger(amount) || amount <= 0) throw new Error("amount must be positive integer");
	if (!reference || typeof reference !== "string") throw new Error("reference required");
	if (!idempotencyKey || typeof idempotencyKey !== "string") throw new Error("idempotencyKey required");

	const ledgerRef = db.collection("balance_ledger").doc(idempotencyKey);
	const balanceRef = db.collection("purchased_balances").doc(uid + "_" + currency);

	let result = { credited: false, balance: 0 };
	await db.runTransaction(async (txn) => {
		const existing = await txn.get(ledgerRef);
		if (existing.exists) {
			// Idempotent: already processed.
			const balSnap = await txn.get(balanceRef);
			result = { credited: false, balance: balSnap.exists ? (balSnap.data().amount || 0) : 0, idempotent: true };
			return;
		}
		const balSnap = await txn.get(balanceRef);
		const prev = balSnap.exists ? (balSnap.data().amount || 0) : 0;
		const next = prev + amount;
		txn.set(balanceRef, { uid, currency, amount: next, updatedAt: new Date() }, { merge: true });
		txn.set(ledgerRef, {
			uid,
			currency,
			amount,
			type: "credit",
			source: "purchased",
			reference,
			actorUid: actorUid || "system",
			idempotencyKey,
			createdAt: new Date(),
			balanceAfter: next,
		});
		result = { credited: true, balance: next };
	});
	return result;
}

async function getPurchasedBalance(db, uid, currency) {
	if (!uid || !validateCurrency(currency)) return 0;
	const snap = await db.collection("purchased_balances").doc(uid + "_" + currency).get();
	if (!snap.exists) return 0;
	return snap.data().amount || 0;
}

module.exports = { CURRENCIES, validateCurrency, creditPurchasedBalance, getPurchasedBalance };
