# تحدّي الكسور العشرية — المعلمة عهود الشراري | الابتدائية ٣٢٢

تطبيق ويب مباشر ومتزامن لمسابقة رياضيات تفاعلية للصف السادس الابتدائي (٢٠ سؤالًا في الكسور العشرية).

## التشغيل على الإنترنت (ليتمكّن ٣٠ طالبة من الدخول من جوالاتهن أثناء الحصة عن بُعد)

### الطريقة السريعة (Render.com مجانًا)
1. ارفعي مجلد `decimal-challenge` إلى مستودع GitHub.
2. أنشئي حسابًا مجانيًا في [Render](https://render.com) ← اختاري **New Web Service**.
3. اربطي المستودع وحدّدي:
   - **Environment**: `Python 3`
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `uvicorn server:app --host 0.0.0.0 --port $PORT`
4. بعد التشغيل ستحصلين على رابط عام مثل `https://decimal-challenge.onrender.com` تفتحينه من جهازك، وتُعطين الطالبات الكود أو الرابط المباشر.

### التشغيل المحلي (من جهاز المعلمة)
```bash
pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8000
```
ثم افتحي المتصفح على `http://localhost:8000`.
