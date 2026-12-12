import sys, json, time
from multiprocessing import Pool
import vehicle, optim
spec = vehicle.make_spec(650, 33, 26000/33, 30, 320, 6, 1500, 120)
TP=[8,16,28,42,56,70,84,98,112,130]
x0=[88.0,84,76,66,55,45,36,28,20,195,2.0,589]
if __name__=="__main__":
    with Pool(24) as pool:
        for pl in (60,80,100):
            t=time.time()
            x,b=optim.es(spec,TP,pl,x0,{},gens=40,pop=48,pool=pool)
            print(pl,round(b,2),[round(v,1) for v in x],round(time.time()-t),flush=True)
