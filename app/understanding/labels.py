"""Label exemplars (few-shot prototypes) for the local semantic classifier. English, Arabic (MSA + Egyptian), mixed.

These sentences are the ONLY supervision the local classifier has. They are written independently of the benchmark
emails (the benchmark dev/test split lives in benchmark/ and is never copied here). No model is trained or fine-tuned.
"""
EXEMPLARS: dict[str, list[str]] = {
 "customer_request": [
  "Please send me a copy of the contract.", "Could you update my delivery address on the account?",
  "I would like to change my subscription plan.", "We need a quotation for 50 units.",
  "Kindly arrange a technical visit to our office.", "I want to cancel my order.",
  "أرجو إرسال نسخة من العقد.", "ممكن تغيروا عنوان التوصيل على حسابي؟", "أريد تغيير باقة الاشتراك.",
  "محتاجين عرض سعر لـ 50 قطعة.", "من فضلكم رتبوا زيارة فنية للمكتب.", "عايز ألغي الطلب.",
  "Please اعملولي update للعنوان على الحساب.", "محتاج quotation لعدد 20 جهاز."],
 "complaint": [
  "I am very disappointed with the service, this is unacceptable.", "The product arrived damaged and nobody helps me.",
  "This is the third time the same problem happens and I am angry.", "Your team was rude and the delay cost us money.",
  "I want to file a complaint about the poor service.", "The invoice is wrong again and I am frustrated.",
  "أنا غير راضٍ إطلاقاً عن الخدمة، هذا غير مقبول.", "وصلني المنتج تالف ولا أحد يرد علي.",
  "هذه المرة الثالثة التي تتكرر فيها المشكلة وأنا غاضب.", "الموظف كان وقح والتأخير كلفنا خسارة.",
  "عايز أقدم شكوى، الخدمة وحشة جدا.", "الفاتورة غلط تاني وأنا زهقت.",
  "المنتج وصل broken وده مش مقبول خالص."],
 "follow_up": [
  "Following up on my previous email, I have not received any reply.", "Just checking again, any update on this?",
  "Sending a reminder about my earlier message.", "I wrote to you last week and I am still waiting for an answer.",
  "This is my second email about the same matter.", "Any news regarding my previous request?",
  "بالإشارة إلى رسالتي السابقة، لم أتلق أي رد حتى الآن.", "أتابع معكم بخصوص رسالتي الأخيرة، هل من جديد؟",
  "هذا تذكير برسالتي السابقة.", "كتبت لكم الأسبوع الماضي وما زلت أنتظر الرد.",
  "بتابع معاكم تاني، لسه مفيش رد على الإيميل اللي فات.", "تذكير: لسه مستني ردكم follow up على طلبي."],
 "status_inquiry": [
  "What is the status of my order?", "Where is my shipment? When will it arrive?",
  "Can you tell me where my request stands?", "Is my refund processed yet?",
  "Has the payment been received and the order confirmed?", "How long until my application is completed?",
  "ما هي حالة طلبي؟", "أين شحنتي ومتى ستصل؟", "هل تم تنفيذ طلب الاسترداد؟",
  "الطلب وصل لحد فين؟", "هو الطلب اتأكد ولا لسه؟", "عايز أعرف status الشحنة بتاعتي."],
 "new_issue": [
  "I am writing to report a new problem with the system, it stopped working today.",
  "I cannot log in to my account since this morning.", "Something went wrong: the machine shows an error and will not start.",
  "We found a defect in the batch we received yesterday.", "I want to report an issue I have just discovered.",
  "أود الإبلاغ عن مشكلة جديدة، النظام توقف عن العمل اليوم.", "لا أستطيع تسجيل الدخول إلى حسابي منذ هذا الصباح.",
  "ظهرت مشكلة في الجهاز ولا يعمل.", "اكتشفنا عيباً في الدفعة التي استلمناها أمس.",
  "فيه مشكلة جديدة النهارده، الجهاز مش بيشتغل ومعاه error."],
 "information_request": [
  "Could you explain what documents are required for registration?", "What are your working hours and pricing options?",
  "I would like to know the warranty terms of this product.", "Can you share details about the available payment methods?",
  "Please tell me how the return policy works.", "Do you offer this service in Alexandria?",
  "ما هي المستندات المطلوبة للتسجيل؟", "أود معرفة شروط الضمان لهذا المنتج.",
  "هل تقدمون هذه الخدمة في الإسكندرية؟", "ممكن تشرحوا سياسة الاسترجاع؟",
  "إيه الأوراق المطلوبة للتسجيل وكام التكلفة؟"],
 "document_submission": [
  "Please find the signed contract attached.", "I am sending the requested documents as attachments.",
  "Attached is the scanned ID and the proof of payment.", "Here are the files you asked for, see the attachment.",
  "I have uploaded the completed form and the invoice copy.",
  "مرفق العقد الموقع.", "أرسل لكم المستندات المطلوبة في المرفقات.", "تجدون مرفقاً صورة الهوية وإثبات الدفع.",
  "ابعتلكم الملفات المطلوبة مرفقة مع الإيميل.", "مرفق الـ invoice والعقد الموقّع."],
 "deadline_notification": [
  "Please note that the offer expires on the 20th, we must have your answer before then.",
  "This is to inform you that the deadline for submission is next Thursday.",
  "We need the goods delivered no later than the end of the month.", "The final date to confirm is 15 December.",
  "Our audit takes place on Sunday, so we need the report before that.",
  "نحيطكم علماً بأن آخر موعد للتقديم يوم الخميس القادم.", "يجب التسليم في موعد أقصاه نهاية الشهر.",
  "العرض ينتهي يوم ٢٠ ديسمبر ونحتاج ردكم قبل ذلك.", "لازم نستلم قبل يوم الأحد عشان المراجعة."],
 "payment_related": [
  "I made the bank transfer yesterday, please confirm you received the payment.", "When will I receive my refund?",
  "The invoice amount is different from the quotation, please check.", "I was charged twice for the same order.",
  "Can you send the payment details and an invoice for the last month?", "Our payment is delayed, can we pay in two installments?",
  "قمت بتحويل المبلغ أمس، أرجو تأكيد استلام الدفعة.", "متى سأستلم المبلغ المسترد؟",
  "قيمة الفاتورة تختلف عن عرض السعر، يرجى المراجعة.", "تم خصم المبلغ مرتين على نفس الطلب.",
  "حولت الفلوس امبارح، ممكن تأكدوا إنها وصلت؟", "عايز فاتورة الشهر اللي فات وطريقة الدفع."],
 "other": [
  "Thank you very much, have a nice day.", "Happy new year to your whole team.",
  "We would be glad to meet you at the exhibition next year.", "Greetings from our company, we offer marketing services.",
  "شكراً جزيلاً لكم، يوماً سعيداً.", "كل عام وأنتم بخير.", "تحية طيبة وبعد، نود التعريف بخدمات شركتنا للتسويق.",
  "شكرا ليكم على تعاونكم."],
}

SENTIMENT_EXEMPLARS = {
 "negative": ["I am extremely unhappy and angry about this.", "This is unacceptable and the worst service I have had.",
              "أنا غاضب جدا وهذا غير مقبول.", "الخدمة سيئة جدا ومش راضي خالص."],
 "neutral": ["I would like to ask about the status of my order.", "Please send me the document.",
             "أرجو إرسال المستند المطلوب.", "عايز أسأل عن حالة الطلب."],
 "positive": ["Thank you so much, great service, I am very happy.", "Excellent work, thanks for the quick help.",
              "شكرا جزيلا، خدمة ممتازة وأنا سعيد جدا.", "تسلم ايديكم، شغل رائع."],
}

# Sentence-level "this sentence asks for something" prototypes (used with the rule cues in analyzer.py).
ASK_EXEMPLARS = [
 "Please send me the invoice.", "Can you confirm the delivery date?", "I need an update on my request.",
 "Could you let me know what is happening?", "When will this be fixed?",
 "أرجو إفادتي بالموعد.", "هل يمكنكم تأكيد موعد التسليم؟", "محتاج رد على طلبي.", "ممكن تعرفوني إيه اللي حصل؟", "متى سيتم الحل؟"]
NOT_ASK_EXEMPLARS = [
 "Thank you for your help.", "Best regards, Ahmed.", "I received your message.", "The package arrived on Sunday.",
 "شكرا لكم.", "مع تحياتي، أحمد.", "استلمت رسالتكم.", "وصلت الشحنة يوم الأحد."]
