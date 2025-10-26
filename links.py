from firebase_dynamic_links import DynamicLinks
from constants import API_KEY, DOMAIN, LINK_URL

def generateExmLink(exm_key, exm_name):
	params = {
		"androidInfo": {
			"androidPackageName": 'com.clp.examer',
			"androidFallbackLink": 'http://exmr.rf.gd',
			"androidMinPackageVersionCode": '1'
		},
		"socialMetaTagInfo": {
			"socialTitle": exm_name,
			"socialDescription": "Follow this link to view it in Examer App.",
			"socialImageLink":'https://exmr.rf.gd/s.logo.png'
		}
	}
	url = LINK_URL + '/exm?' + exm_key
	return DynamicLinks(API_KEY , DOMAIN).generate_dynamic_link(url,True,params)

def generateClsLink(cls_code, cls_n):
	params = {
		"androidInfo": {
			"androidPackageName": 'com.clp.examer',
			"androidFallbackLink": 'http://exmr.rf.gd',
			"androidMinPackageVersionCode": '1'
		},
		"socialMetaTagInfo": {
			"socialTitle": cls_n,
			"socialDescription": "Follow this link to join the class in Examer App.",
			"socialImageLink":'https://exmr.rf.gd/s.logo.png'
		}
	}
	url = LINK_URL + '/join?' + cls_code
	return DynamicLinks(API_KEY , DOMAIN).generate_dynamic_link(url,False,params)

