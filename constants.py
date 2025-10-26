class TrigPayload():
	"""TrigPayload Constants."""
	def __init__(self):
		super(TrigPayload, self).__init__()

		self.url = "https://api.atrigger.com/v1/tasks/create"
		self.del_url = "https://api.atrigger.com/v1/tasks/delete"

		self.f = ''
		self.t = None
		self.p = {
			"key": "4612461024057122367",
			"secret":"P5CzWmnjwIV54CtUZJ2R7d2p6ED29T",
			"count":"1",
			"timeSlice": "0second"
		}

	def s(self, k,v):
		self.p[k] = v

	def g(self):
		if self.t: self.p["first"] = self.t
		if self.f: self.p["url"] = "https://examer-client.herokuapp.com/internal/"+self.f
		return self.p

API_KEY = 'AIzaSyDuKaLpoEZwSV67nu4xrPa2Mhp1LqyEkBw'
DOMAIN = 'exmr.page.link'
LINK_URL = 'https://exmr.rf.gd'