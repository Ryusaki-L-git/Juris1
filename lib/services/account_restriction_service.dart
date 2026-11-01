import 'package:cloud_functions/cloud_functions.dart';
import 'package:firebase_auth/firebase_auth.dart';

class AccountRestrictionService {
  AccountRestrictionService._();
  static final AccountRestrictionService instance = AccountRestrictionService._();

  Future<Map<String, dynamic>?> check() async {
    final uid = FirebaseAuth.instance.currentUser?.uid;
    if (uid == null) return null;
    try {
      final result = await FirebaseFunctions.instance.httpsCallable('checkAccountRestriction').call();
      final data = result.data as Map;
      if (data['restricted'] == true) {
        return data['restriction'] as Map<String, dynamic>?;
      }
      return null;
    } catch (_) {
      return null;
    }
  }
}
