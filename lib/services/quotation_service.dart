import 'package:cloud_functions/cloud_functions.dart';
import 'package:firebase_auth/firebase_auth.dart';

class QuotationService {
  QuotationService._();
  static final QuotationService instance = QuotationService._();

  FirebaseFunctions get _functions => FirebaseFunctions.instance;

  Future<String> submitIndividualRequest({
    required int storageGb,
    required int caseTokens,
    required int jurisCredits,
    int? durationMonths,
    String? additionalRequirements,
  }) async {
    final uid = FirebaseAuth.instance.currentUser?.uid;
    if (uid == null) throw StateError('Not signed in');
    final result = await _functions.httpsCallable('submitIndividualQuoteRequest').call({
      'storageGb': storageGb,
      'caseTokens': caseTokens,
      'jurisCredits': jurisCredits,
      'durationMonths': durationMonths,
      'additionalRequirements': additionalRequirements,
    });
    return (result.data as Map)['quoteId'] as String;
  }

  Future<String> submitChamberRequest({
    required int members,
    required int sharedStorageGb,
    required int sharedCaseTokens,
    required int sharedJurisCredits,
    String? chamberName,
    Map<String, dynamic>? memberAllocations,
    String? additionalRequirements,
  }) async {
    final uid = FirebaseAuth.instance.currentUser?.uid;
    if (uid == null) throw StateError('Not signed in');
    final result = await _functions.httpsCallable('submitChamberQuoteRequest').call({
      'members': members,
      'sharedStorageGb': sharedStorageGb,
      'sharedCaseTokens': sharedCaseTokens,
      'sharedJurisCredits': sharedJurisCredits,
      'chamberName': chamberName,
      'memberAllocations': memberAllocations,
      'additionalRequirements': additionalRequirements,
    });
    return (result.data as Map)['quoteId'] as String;
  }

  Future<String> submitEnterpriseEnquiry({
    required String firmName,
    required int memberCount,
    required int storageGb,
    required int caseTokens,
    required int jurisCredits,
    String? contactInfo,
    String? additionalRequirements,
  }) async {
    final uid = FirebaseAuth.instance.currentUser?.uid;
    if (uid == null) throw StateError('Not signed in');
    final result = await _functions.httpsCallable('submitEnterpriseEnquiry').call({
      'firmName': firmName,
      'memberCount': memberCount,
      'storageGb': storageGb,
      'caseTokens': caseTokens,
      'jurisCredits': jurisCredits,
      'contactInfo': contactInfo,
      'additionalRequirements': additionalRequirements,
    });
    return (result.data as Map)['enquiryId'] as String;
  }

  Future<List<Map<String, dynamic>>> listMyQuotations() async {
    final result = await _functions.httpsCallable('listMyQuotations').call();
    final data = result.data as Map;
    return (data['quotations'] as List).cast<Map<String, dynamic>>();
  }

  Future<Map<String, dynamic>> getMyQuotation(String quoteId) async {
    final result = await _functions.httpsCallable('getMyQuotation').call({'quoteId': quoteId});
    return (result.data as Map)['quotation'] as Map<String, dynamic>;
  }

  Future<void> acceptQuotation(String quoteId) async {
    await _functions.httpsCallable('acceptQuotation').call({'quoteId': quoteId});
  }

  Future<void> declineQuotation(String quoteId) async {
    await _functions.httpsCallable('declineQuotation').call({'quoteId': quoteId});
  }
}
